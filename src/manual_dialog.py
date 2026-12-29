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
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

import manual_sync as manual
from appearance import EmptyState, Picker, button, label, mark, panel, recolor_buttons, tone
from cx_dialog import Work
from motion import FlowBar, dissolve
from sync import LABEL, size
from sync_confirmation import confirm_sync


class SkippedChats(QDialog):
    def __init__(self, parent, rows):
        super().__init__(parent)
        self.setWindowTitle("TwinSync  ·  跳过的聊天")
        self.resize(890, 465)
        self.setMinimumSize(640, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(mark("branch", 0, 36, 18))
        head.addWidget(label(f"跳过的聊天  ·  {len(rows)} 条", "h"))
        head.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索聊天、项目或原因")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(260)
        head.addWidget(self.search)
        layout.addLayout(head)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.empty = EmptyState(self.tree, "没有匹配的聊天", "chat")
        self.tree.setHeaderLabels(["聊天", "项目", "跳过原因"])
        self.tree.setColumnWidth(0, 265)
        self.tree.setColumnWidth(1, 154)
        self.tree.setWordWrap(True)
        self.tree.setTextElideMode(Qt.ElideNone)
        self.tree.setStyleSheet("QTreeWidget::item { padding: 9px 4px; }")
        for row in rows:
            values = [row[k] for k in ("title", "project", "reason")]
            item = QTreeWidgetItem(self.tree, values)
            for i, value in enumerate(values):
                item.setToolTip(i, value)
        layout.addWidget(self.tree, 1)
        foot = QHBoxLayout()
        self.tip = label("这些聊天不会参与本次操作。处理原因后可重新扫描。", "small")
        foot.addWidget(self.tip, 1)
        close = button("关闭")
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        layout.addLayout(foot)
        self.search.textChanged.connect(self.filter_rows)
        recolor_buttons(self)

    def filter_rows(self, text):
        query = text.strip().casefold()
        shown = 0
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            visible = any(query in item.text(col).casefold() for col in range(3))
            item.setHidden(not visible)
            shown += visible
        self.empty.setVisible(not shown)
        self.tip.setText(
            f"找到 {shown} 条聊天" if query else "这些聊天不会参与本次操作。处理原因后可重新扫描。"
        )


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
        if not chat:
            self.kind.addItem("普通文件", "files")
            self.kind.addItem("文件夹", "folders")
        self.kind.addItem("Codex 聊天", "chats")
        self.kind.addItem("单端保留管理", "rules")
        self.kind.currentIndexChanged.connect(self.preview)
        head.addWidget(self.kind)
        self.same = QCheckBox("显示相同项")
        self.same.setToolTip("列出两端相同的内容，方便设为单端保留或两端删除")
        self.same.clicked.connect(self.preview)
        head.addWidget(self.same)
        self.manage = button("单端保留管理", "folder", "link")
        self.manage.clicked.connect(lambda: self.kind.setCurrentIndex(self.kind.findData("rules")))
        head.addWidget(self.manage)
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
        self.batch_widgets = [label("批量设置可见项", "small")]
        bar.addWidget(self.batch_widgets[0])
        for side in LABEL:
            btn = button(LABEL[side] + " → " + LABEL[manual.PEER[side]])
            btn.setToolTip("只勾选来源端存在的可见项，目标独有项保留，删除须单独勾选")
            btn.clicked.connect(lambda _, s=side: self.batch(s))
            self.batch_widgets.append(btn)
            bar.addWidget(btn)
        clear = button("清空选择")
        clear.clicked.connect(lambda: self.batch(""))
        bar.addWidget(clear)
        tree = self.tree = QTreeWidget()
        tree.setHeaderLabels(["名称", "台式机", "笔记本", "操作"])
        self.empty = EmptyState(tree, "没有匹配的项目", "folder")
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
        tree.itemClicked.connect(self.edit_action)
        layout.addWidget(tree, 1)
        self.bar = FlowBar()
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
        self.skipped_btn = button("查看跳过")
        self.skipped_btn.clicked.connect(self.show_skipped)
        self.skipped_btn.hide()
        foot.addWidget(self.skipped_btn)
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
        self.skipped_btn.setEnabled(not busy)
        self.manage.setEnabled(not busy)
        self.same.setEnabled(not busy)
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

    def show_skipped(self):
        rows = (self.snapshot or {}).get("skip_details")
        if not self.busy and rows:
            SkippedChats(self, rows).exec()

    def preview(self, *_):
        if self.busy:
            return
        self.skipped_btn.hide()
        self.snapshot = None
        self.items.clear()
        self.tree.clear()
        self.search.clear()
        kind = self.kind.currentData()
        chat = kind == "chats"
        self.wait.setVisible(chat)
        self.configure(kind)
        include = self.same.isChecked() and kind in ("files", "chats")
        self.info.setStyleSheet("")
        self.empty.hide()
        self.info.setText("正在读取两端差异…")
        self.run(lambda session, _: manual.scan(session, kind, self.scope, include_equal=include))

    def configure(self, kind):
        rules = kind == "rules"
        self.same.setVisible(kind in ("files", "chats"))
        self.manage.setVisible(not rules)
        self.wait.setVisible(kind == "chats")
        for widget in self.batch_widgets:
            widget.setVisible(kind in ("files", "chats"))
        self.tree.setHeaderLabels(["名称", "台式机", "笔记本", "操作"])
        scope = "、".join(self.scope) or "全部目录"
        self.hint.setToolTip(scope)
        if len(scope) > 45:
            scope = scope[:42] + "…"
        tips = {
            "files": scope
            + "    ·    仅保留会删除另一端的副本，之后不再自动补回。可指定旧版覆盖新版。",
            "chats": "近 14 天主对话    ·    两端已有的旧对话只更新名称和项目    ·    单端保留按对话 ID 生效",
            "folders": scope
            + "    ·    操作包含全部子目录和文件。单端保留也适用于以后新增的文件。",
            "rules": "恢复双向同步只解除规则。下次扫描时重新比较，确认同步后才会补回副本。",
        }
        self.hint.setText(tips[kind])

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
            dissolve(self.go)

    def show_plan(self, data):
        self.snapshot = None
        self.items.clear()
        self.tree.clear()
        self.search.clear()
        self.groups = {}
        self.snapshot = data
        self.empty.setText("当前范围没有可列出的项目")
        self.empty.setVisible(not data["rows"])
        self.skipped_btn.setVisible(bool(data.get("skip_details")))
        self.skipped_btn.setText(f"查看跳过（{len(data.get('skip_details', []))}）")
        self.configure(data["kind"])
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
            kind = self.snapshot["kind"]
            if kind == "folders":
                text = f"{len(meta['files'])} 个文件   {size(sum(i[1] for i in meta['files'].values()))}"
                values.append(text)
                tips.append(LABEL[s] + " · " + text + f" · {len(meta['dirs']) - 1} 个子目录")
                continue
            if kind == "rules":
                values.append("仅此端保留")
                tips.append("保留位置 · " + LABEL[s])
                continue
            if kind == "files":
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
        prefix = (
            "已保留"
            if row.get("held")
            else "相同"
            if row.get("same")
            else "仅改名"
            if row.get("name_only")
            else "改名与归属"
            if row.get("name_and_project")
            else "仅归属"
            if row.get("project_only")
            else ""
        )
        if row.get("older_pair"):
            prefix = "旧对话 · " + prefix
        name = (prefix + " · " if prefix else "") + row["title"]
        item = QTreeWidgetItem(root, [name, *values, ""])
        item.setCheckState(0, Qt.Unchecked)
        tooltip = "\n".join(
            [name, *tips, key] if self.snapshot["kind"] == "chats" else [name, *tips]
        )
        for i in range(3):
            item.setToolTip(i, tooltip)
        item.setData(0, Qt.UserRole, key)
        self.items[key] = (item, None)
        if self.snapshot["kind"] == "rules":
            self.cell_text(item, manual.RESTORE)
        elif len(self.snapshot["rows"]) > 100:
            # Thousands of live combo boxes are expensive. Create them on first use.
            self.cell_text(item, "")
        else:
            self.ensure_picker(key)

    def cell_text(self, item, code):
        item.setData(3, Qt.UserRole, code)
        checked = item.checkState(0) == Qt.Checked
        title = manual.caption(code)
        if code in manual.REMOVE and not checked:
            title = "勾选删除 · " + LABEL[manual.REMOVE[code]]
        item.setText(3, "  " + title + ("    ▾" if code != manual.RESTORE else ""))
        task = self.snapshot["rows"][item.data(0, Qt.UserRole)]
        danger = checked and manual.targets(task, code)
        item.setForeground(
            3, QColor("#" + tone(5)[0] if danger else "#" + tone(0 if code else 4)[0])
        )

    def edit_action(self, item, col):
        key = item.data(0, Qt.UserRole)
        if col != 3 or key not in self.items:
            return
        if self.snapshot["kind"] == "rules":
            item.setCheckState(0, Qt.Unchecked if item.checkState(0) == Qt.Checked else Qt.Checked)
            return
        self.ensure_picker(key).showPopup()

    def ensure_picker(self, key):
        item, pick = self.items[key]
        if pick is not None:
            return pick
        row = self.snapshot["rows"][key]
        code_before = item.data(3, Qt.UserRole) or ""
        pick = Picker()
        pick.addItem("选择操作", "")
        for code in row["copies"]:
            pick.addItem(manual.caption(code), code)
        if not row.get("older_pair"):
            if not row.get("held"):
                for side in row["meta"]:
                    pick.addItem(manual.caption("keep_" + side), "keep_" + side)
            if len(row["meta"]) == 2:
                code = manual.BOTH
            else:
                code = "drop_" + next(iter(row["meta"]))
            pick.addItem(manual.caption(code), code)
            pick.setItemData(pick.count() - 1, QColor("#" + tone(5)[0]), Qt.ForegroundRole)
        pick.setCurrentIndex(pick.findData(code_before))
        with QSignalBlocker(self.tree):
            item.setText(3, "")
        pick.setFixedHeight(34)
        self.tree.setItemWidget(item, 3, pick)
        self.items[key] = (item, pick)
        pick.currentIndexChanged.connect(lambda _: self.decide(key))
        return pick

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
        if col != 0:
            return
        key = item.data(0, Qt.UserRole)
        if key not in self.items:
            return
        pick = self.items[key][1]
        code = pick.currentData() if pick else item.data(3, Qt.UserRole)
        if not pick:
            with QSignalBlocker(self.tree):
                self.cell_text(item, code)
        if not code and item.checkState(0) == Qt.Checked:
            pick = self.ensure_picker(key)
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
        self.empty.setText("没有匹配的项目" if term else "当前范围没有可列出的项目")
        self.empty.setVisible(not any(not group.isHidden() for group, _ in self.groups.values()))
        self.count()

    def batch(self, side):
        with QSignalBlocker(self.tree):
            for k, (item, pick) in self.items.items():
                if side and (item.isHidden() or not item.parent().isExpanded()):
                    continue
                row = self.snapshot["rows"][k]
                if self.snapshot["kind"] == "rules":
                    item.setCheckState(0, Qt.Unchecked)
                    continue
                select = side in row["copies"]
                code = (
                    side
                    if select
                    else ("drop_" + manual.PEER[side] if side and side not in row["meta"] else "")
                )
                item.setCheckState(0, Qt.Checked if select else Qt.Unchecked)
                if pick:
                    with QSignalBlocker(pick):
                        pick.setCurrentIndex(pick.findData(code))
                else:
                    self.cell_text(item, code)
        self.count()

    def choices(self):
        picked = {}
        for k, (item, p) in self.items.items():
            if item.checkState(0) == Qt.Checked:
                code = p.currentData() if p else item.data(3, Qt.UserRole)
                if code:
                    picked[k] = code
        return picked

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
            if pick is None:
                continue
            danger = bool(manual.targets(self.snapshot["rows"][k], action))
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
                pick.setStyleSheet(
                    f"QComboBox {{color:#{tone(5)[0]};font-weight:600;}}" if danger else ""
                )
        n = len(selected)
        counts = [
            f"{manual.caption(a)} {list(selected.values()).count(a)} 项"
            for a in LABEL
            if a in selected.values()
        ]
        for code in (*manual.KEEP, manual.RESTORE):
            amount = list(selected.values()).count(code)
            if amount:
                counts.append(f"{manual.caption(code)} {amount} 项")
        deletes = sum(len(manual.targets(self.snapshot["rows"][k], a)) for k, a in selected.items())
        if deletes:
            counts.append(f"将删除 {deletes} 份")
        if hidden:
            counts.append(f"含隐藏 {hidden} 项")
        if pending:
            counts.append(f"{pending} 项待选操作")
        if self.snapshot["skipped"]:
            counts.append(f"跳过 {self.snapshot['skipped']} 项")
        self.info.setText(
            "    ·    ".join(counts)
            or (
                ("勾选要恢复的规则。" if self.items else "暂无单端保留规则。")
                if self.snapshot["kind"] == "rules"
                else ("逐项选择要执行的操作。" if self.items else "当前范围没有可处理的差异。")
            )
        )
        self.info.setStyleSheet(f"color:#{tone(5)[0]}" if deletes else "")
        self.go.setText(
            ("恢复双向同步" if self.snapshot["kind"] == "rules" else "执行所选操作") + f"（{n}）"
        )
        self.go.setEnabled(bool(n) and not pending)

    def apply(self):
        choices = self.choices()
        if self.busy or not choices or not self.go.isEnabled():
            return
        snap = self.snapshot
        wait = self.wait.isChecked()
        try:
            manual.validate(snap, choices)
        except ValueError as exc:
            self.info.setText(str(exc))
            return
        details, deletes = manual.details(snap, choices)
        msg = [self.info.text()]
        if snap["kind"] == "rules":
            msg.append("只解除勾选的保留规则，不会立刻复制或删除内容。")
        else:
            if any(a in manual.KEEP for a in choices.values()):
                msg.append(
                    "只保留指定设备的现有内容，另一端独有的内容也会删除。可在「单端保留管理」解除规则。"
                )
            if any(a == manual.BOTH for a in choices.values()):
                msg.append("两端删除会永久删除两台设备上的所选内容。")
            if any(snap["rows"][k].get("older_pair") for k in choices):
                msg.append("旧对话只改名称和项目，两边的聊天正文各自保留。")
            if any(
                a in LABEL and not snap["rows"][k].get("older_pair") for k, a in choices.items()
            ):
                msg.append("按指定来源覆盖，即使旧版本也会生效。")
            if deletes or any(a in LABEL for a in choices.values()):
                msg.append("覆盖和删除均不留备份。")
        need = manual.receivers(snap["kind"], choices, snap["rows"])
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
