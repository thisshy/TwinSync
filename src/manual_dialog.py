"""Review only explicit file or chat decisions, outside automatic sync."""

import threading
import time
from collections import Counter

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QStyledItemDelegate,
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
        layout.setSpacing(9)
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


class ReviewCells(QStyledItemDelegate):
    """Keep activity and size visible even if a long title needs elision."""

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        lines = index.data(Qt.UserRole + 1) or 1
        hint.setHeight(max(32, lines * option.fontMetrics.lineSpacing() + 11))
        return hint

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if not option.rect.isValid() or not index.parent().isValid():
            return
        parts = option.text.splitlines()
        metrics = option.fontMetrics
        width = option.rect.width() - 12
        if (
            index.column() in (1, 2)
            and len(parts) == 2
            and metrics.horizontalAdvance(parts[0]) > width
        ):
            # Use at most two lines for the title and reserve the last line for the time.
            n = max(1, len(metrics.elidedText(parts[0], Qt.ElideRight, width)) - 1)
            parts[:1] = [parts[0][:n], parts[0][n:]]
        if index.column() != 0:
            option.text = "\u2028".join(
                metrics.elidedText(part, Qt.ElideRight, width) for part in parts
            )


class ActionPicker(Picker):
    def __init__(self, tree):
        super().__init__(tree.viewport())
        self.tree = tree
        self.view().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Hide and obj is self.view():
            # Escape and clicking elsewhere can close the popup without hidePopup().
            QTimer.singleShot(0, self, self.finish)
        return super().eventFilter(obj, event)

    def finish(self):
        if not self.view().isVisible() and self.isVisible():
            self.hide()
            self.tree.setFocus()


class ManualDialog(QDialog):
    def __init__(self, parent, scope, chat=False):
        super().__init__(parent)
        self.scope = list(scope)
        self.changed_data = False
        self.busy = False
        self.snapshot = None
        self.items = {}
        self.selected = {}
        self.pending = set()
        self.risky = set()
        self.filter_mode = ""
        self.current_editor = None
        self.setWindowTitle("TwinSync  ·  手动同步")
        self.resize(1100, 700)
        self.setMinimumSize(910, 580)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(9)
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
        self.review_buttons = {}
        for mode in ("selected", "risk"):
            btn = button("", "", "link")
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, m=mode: self.show_subset(m if checked else ""))
            bar.addWidget(btn)
            self.review_buttons[mode] = btn
        self.batch_widgets = [label("可见项", "small")]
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
        tree.setItemDelegate(ReviewCells(tree))
        tree.setAccessibleName("手动同步清单，回车选择操作，空格勾选，Ctrl+C 复制当前项")
        tree.installEventFilter(self)
        tree.currentItemChanged.connect(self.show_current)
        tree.itemCollapsed.connect(lambda _: self.count())
        tree.itemExpanded.connect(lambda _: self.count())
        tree.setIndentation(17)
        tree.setAllColumnsShowFocus(True)
        tree.setSelectionMode(QTreeWidget.SingleSelection)
        tree.header().setStretchLastSection(False)
        tree.itemChanged.connect(self.ticked)
        tree.itemClicked.connect(self.edit_action)
        layout.addWidget(tree, 1)
        self.preview_text = QPlainTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_text.setAccessibleName("当前对话两端名称和时间")
        self.preview_text.setStyleSheet("QPlainTextEdit { padding:2px 6px; }")
        self.preview_text.setFixedHeight(3 * self.fontMetrics().lineSpacing() + 18)
        self.preview_text.hide()
        layout.addWidget(self.preview_text)
        self.bar = FlowBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        layout.addWidget(self.bar)
        self.info = label("", "strong")
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        totals = QHBoxLayout()
        totals.addWidget(self.info, 1)
        self.removals = label("", "strong")
        self.removals.setStyleSheet(f"color:#{tone(5)[0]}")
        totals.addWidget(self.removals)
        layout.addLayout(totals)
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
        self.reset_list()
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
        self.reset_list()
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
        chat = kind == "chats"
        self.tree.setHeaderLabels(["差异 / 项目" if chat else "名称", *LABEL.values(), "操作   ↵"])
        for col, width in enumerate((144, 0, 0, 222) if chat else (0, 168, 168, 206)):
            self.tree.header().setSectionResizeMode(
                col, QHeaderView.Interactive if width else QHeaderView.Stretch
            )
            if width:
                self.tree.setColumnWidth(col, width)
        scope = "、".join(self.scope) or "全部目录"
        self.hint.setToolTip(scope)
        if len(scope) > 45:
            scope = scope[:42] + "…"
        tips = {
            "files": scope
            + "    ·    仅保留会删除另一端的副本，之后不再自动补回。可指定旧版覆盖新版。",
            "chats": "近 14 天主对话 · 旧对话仅更新名称和项目 · 单端保留按对话 ID 生效 · 回车选操作，Ctrl+C 复制",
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
                self.reset_list()
            return
        self.show_plan(data)
        if self.applying:
            self.info.setText(self.applied_summary)
            dissolve(self.go)

    def reset_list(self):
        self.snapshot = None
        self.release_picker()
        self.items.clear()
        self.selected.clear()
        self.pending.clear()
        self.risky.clear()
        self.tree.clear()
        self.search.clear()
        self.groups = {}
        self.removals.clear()
        self.preview_text.hide()
        self.filter_mode = ""
        for btn in self.review_buttons.values():
            btn.setChecked(False)
            btn.hide()

    def show_plan(self, data):
        self.reset_list()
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
        kind = self.snapshot["kind"]
        chat = kind == "chats"
        name = row["title"]
        values, tips = [], []
        different = False
        if chat:
            projects = {meta["project"] or "无项目" for meta in row["meta"].values()}
            different = len(projects) > 1
            status = next(
                (
                    label
                    for flag, label in (
                        ("held", "已单端保留"),
                        ("same", "相同"),
                        ("name_only", "仅改名"),
                        ("name_and_project", "改名和归属"),
                        ("project_only", "仅项目归属"),
                    )
                    if row.get(flag)
                ),
                "正文不同" if len(row["meta"]) == 2 else "单端对话",
            )
            if row.get("older_pair"):
                status = "旧 · " + status
            name = status + "\n" + ("项目不同" if different else next(iter(projects)))
        elif row.get("same"):
            name = "相同 · " + name
        for side, device in LABEL.items():
            meta = row["meta"].get(side)
            if meta is None:
                values.append("—")
                continue
            if kind == "folders":
                text = f"{len(meta['files'])} 个文件   {size(sum(i[1] for i in meta['files'].values()))}"
                values.append(text)
                tips.append(device + " · " + text + f" · {len(meta['dirs']) - 1} 个子目录")
            elif kind == "rules":
                values.append("仅此端保留")
                tips.append("保留位置 · " + device)
            else:
                date, n = (meta["date"], meta["bytes"]) if chat else (meta[2] / 1e9, meta[1])
                stamp = time.localtime(date)
                short = time.strftime("%m-%d %H:%M", stamp) + " · " + size(n)
                long = time.strftime("%Y-%m-%d %H:%M:%S", stamp) + " · " + size(n)
                if chat:
                    title = " ".join(manual.chat_title(meta).splitlines())
                    project = (meta["project"] or "无项目") + "\n" if different else ""
                    short = title + "\n" + project + short
                    long = manual.chat_label(meta) + " · 活动 " + long + f" · {meta['count']} 轮"
                    if meta.get("named_at"):
                        long += " · 改名 " + manual.name_time(meta)
                values.append(short)
                tips.append(device + " · " + long)

        item = QTreeWidgetItem(root, [name, *values, ""])
        item.setData(0, Qt.UserRole, key)
        item.setData(0, Qt.UserRole + 1, 3 if chat else 2 if kind == "files" else 1)
        item.setCheckState(0, Qt.Unchecked)
        tooltip = "\n".join([*tips, key] if chat else [name, *tips])
        for i in range(3):
            item.setToolTip(i, tooltip)
        for i, side in enumerate(LABEL, 1):
            item.setData(i, Qt.AccessibleTextRole, LABEL[side] + " · " + values[i - 1])
        self.items[key] = (item, None)
        self.cell_text(item, manual.RESTORE if kind == "rules" else "")

    def cell_text(self, item, code):
        key = item.data(0, Qt.UserRole)
        row = self.snapshot["rows"][key]
        kind = self.snapshot["kind"]
        checked = item.checkState(0) == Qt.Checked
        item.setData(3, Qt.UserRole, code)
        self.selected.pop(key, None)
        self.pending.discard(key)
        self.risky.discard(key)
        title = manual.caption(code)
        color = 4
        if checked and code:
            self.selected[key] = code
            color = 5 if manual.targets(row, code) else 0
            if code in LABEL:
                flags = manual.risks(kind, row, code)
                effect = manual.effect(kind, row, code)
                if kind == "chats" and effect == "覆盖正文" and row["copies"][code].get("rename"):
                    effect = "正文和名称"
                title = effect + " · " + title
                if flags:
                    title += "\n" + " · ".join(flags)
                    color = 3
                    self.risky.add(key)
                if kind == "chats" and row["copies"][code].get("rename"):
                    title += "\n最终「" + manual.chat_title(row["meta"][code]) + "」"
        elif checked:
            self.pending.add(key)
        elif code in manual.REMOVE:
            title = "保留 · 勾选后删除"
        elif code != manual.RESTORE:
            title = "未选 · " + title if code else title
        lines = title.splitlines()
        if code != manual.RESTORE:
            lines[0] += "  ▾"
        item.setText(3, "\n".join(lines))
        item.setToolTip(3, title)
        item.setData(3, Qt.AccessibleTextRole, title)
        item.setForeground(3, QColor("#" + tone(color)[0]))

    def show_current(self, *_):
        item = self.tree.currentItem()
        key = item.data(0, Qt.UserRole) if item else None
        show = (
            key in self.items
            and self.snapshot["kind"] == "chats"
            and not item.isHidden()
            and item.parent().isExpanded()
        )
        first = self.preview_text.isHidden()
        self.preview_text.setVisible(show)
        if show:
            row = self.snapshot["rows"][key]
            lines = [
                LABEL[s] + " · " + manual.chat_label(i) + " · 改名 " + manual.name_time(i)
                for s, i in row["meta"].items()
            ]
            lines.append(item.toolTip(3).replace("\n", " · ") + " · " + key)
            self.preview_text.setPlainText("\n".join(lines))
            if first:
                self.layout().activate()
                self.tree.scrollToItem(item)

    def eventFilter(self, obj, event):
        if obj is self.tree and event.type() == QEvent.KeyPress:
            item = self.tree.currentItem()
            if item and item.parent():
                if event.matches(QKeySequence.Copy):
                    QApplication.clipboard().setText(item.toolTip(0) + "\n" + item.toolTip(3))
                    return True
                if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_F2):
                    self.edit_action(item, 3)
                    return True
                if event.key() == Qt.Key_Space:
                    item.setCheckState(
                        0, Qt.Unchecked if item.checkState(0) == Qt.Checked else Qt.Checked
                    )
                    return True
            elif item and event.key() in (Qt.Key_Return, Qt.Key_Enter):
                item.setExpanded(not item.isExpanded())
                return True
        return super().eventFilter(obj, event)

    def edit_action(self, item, col):
        key = item.data(0, Qt.UserRole)
        if col != 3 or key not in self.items:
            return
        if self.snapshot["kind"] == "rules":
            item.setCheckState(0, Qt.Unchecked if item.checkState(0) == Qt.Checked else Qt.Checked)
            return
        pick = self.ensure_picker(key)
        self.tree.scrollToItem(item)
        rect = self.tree.visualItemRect(item)
        pick.setGeometry(
            self.tree.columnViewportPosition(3),
            rect.center().y() - 17,
            self.tree.columnWidth(3),
            34,
        )
        pick.show()
        pick.setFocus()
        pick.showPopup()

    def release_picker(self):
        if self.current_editor is not None:
            key = self.current_editor
            item, pick = self.items[key]
            self.items[key] = (item, None)
            self.current_editor = None
            pick.hide()
            pick.deleteLater()

    def ensure_picker(self, key):
        item, pick = self.items[key]
        if pick is not None:
            return pick
        self.release_picker()
        row = self.snapshot["rows"][key]
        pick = ActionPicker(self.tree)
        pick.hide()
        pick.setAccessibleName("选择操作 · " + item.toolTip(0))
        pick.addItem("选择操作", "")
        for code in row["copies"]:
            what = manual.effect(self.snapshot["kind"], row, code)
            pick.addItem(what + " · " + manual.caption(code), code)
        if not row.get("older_pair"):
            if not row.get("held"):
                for side in row["meta"]:
                    pick.addItem(manual.caption("keep_" + side), "keep_" + side)
            code = manual.BOTH if len(row["meta"]) == 2 else "drop_" + next(iter(row["meta"]))
            pick.addItem(manual.caption(code), code)
            pick.setItemData(pick.count() - 1, QColor("#" + tone(5)[0]), Qt.ForegroundRole)
        pick.setCurrentIndex(
            pick.findData(item.data(3, Qt.UserRole)) if key in self.selected else 0
        )
        self.items[key] = (item, pick)
        self.current_editor = key
        pick.currentIndexChanged.connect(lambda _: self.decide(key))
        return pick

    def decide(self, key):
        if self.current_editor != key:
            return
        item, pick = self.items[key]
        code = pick.currentData()
        with QSignalBlocker(self.tree):
            item.setCheckState(0, Qt.Checked if code else Qt.Unchecked)
            self.cell_text(item, code)
        self.count()

    def ticked(self, item, col):
        if col != 0:
            return
        key = item.data(0, Qt.UserRole)
        if key not in self.items:
            return
        code = item.data(3, Qt.UserRole)
        self.release_picker()
        with QSignalBlocker(self.tree):
            self.cell_text(item, code)
        self.count()
        if key in self.pending:
            self.edit_action(item, 3)

    def show_subset(self, mode):
        self.filter_mode = mode
        for key, btn in self.review_buttons.items():
            btn.setChecked(key == mode)
        with QSignalBlocker(self.search), QSignalBlocker(self.tree):
            self.search.clear()
            self.tree.expandAll()
        self.filter_rows()

    def filter_rows(self, *_):
        if not self.snapshot:
            return
        term = self.search.text().strip().casefold()
        with QSignalBlocker(self.tree):
            for group, keys in self.groups.values():
                visible = False
                for key in keys:
                    item, _ = self.items[key]
                    match = (
                        not term
                        or term in item.toolTip(0).casefold()
                        or term in item.text(0).casefold()
                    )
                    if self.filter_mode == "selected":
                        match = match and key in self.selected
                    elif self.filter_mode == "risk":
                        match = match and key in self.risky
                    item.setHidden(not match)
                    visible |= match
                group.setHidden(not visible)
        self.empty.setText("没有匹配的项目" if term else "当前范围没有可列出的项目")
        self.empty.setVisible(not any(not group.isHidden() for group, _ in self.groups.values()))
        self.count(filtered=True)

    def batch(self, side):
        self.release_picker()
        with QSignalBlocker(self.tree):
            for k, (item, _) in self.items.items():
                if side and (item.isHidden() or not item.parent().isExpanded()):
                    continue
                row = self.snapshot["rows"][k]
                select = side in row["copies"]
                if self.snapshot["kind"] == "rules":
                    code = manual.RESTORE
                elif select:
                    code = side
                elif side and side not in row["meta"]:
                    code = "drop_" + manual.PEER[side]
                else:
                    code = ""
                item.setCheckState(0, Qt.Checked if select else Qt.Unchecked)
                self.cell_text(item, code)
        self.count()

    def choices(self):
        return self.selected.copy()

    def count(self, *, filtered=False):
        if self.busy or not self.snapshot:
            return
        if not filtered and self.filter_mode:
            if not (self.risky if self.filter_mode == "risk" else self.selected):
                self.show_subset("")
            else:
                self.filter_rows()
            return
        n = len(self.selected)
        rows = self.snapshot["rows"]
        kind = self.snapshot["kind"]
        totals, group_counts, removed = Counter(), Counter(), Counter()
        hidden = folded = copies = 0
        for key, action in self.selected.items():
            item = self.items[key][0]
            parent = item.parent()
            if item.isHidden():
                hidden += 1
            elif not parent.isExpanded():
                folded += 1
            group_counts[id(parent)] += 1
            row = rows[key]
            if sides := manual.targets(row, action):
                copies += len(sides)
                removed[id(parent)] += 1
            if action not in manual.REMOVE and action != manual.BOTH:
                totals[manual.effect(kind, row, action)] += 1
        with QSignalBlocker(self.tree):
            for name, (group, keys) in self.groups.items():
                chosen, deletes = group_counts[id(group)], removed[id(group)]
                status = f"已选 {chosen}" if chosen else ""
                if deletes:
                    status += f" · 将删除 {deletes} 项"
                elif name != "双方都有" and kind != "rules":
                    status += " · 全部保留" if chosen else "全部保留"
                group.setText(
                    0, f"{name} {len(keys)} 项" + ("    ·    " + status if status else "")
                )
        counts = [f"{label} {total}" for label, total in totals.items()]
        self.actions_text = " · ".join(counts)
        directions = Counter(self.selected.values())
        self.direction_text = " · ".join(
            f"{manual.caption(side)} {directions[side]} 项" for side in LABEL if directions[side]
        )
        if self.risky:
            counts.append(
                f"来源或改名较早 {len(self.risky)} 项"
                if kind == "chats"
                else f"来源较早 {len(self.risky)} 项"
            )
        if hidden or folded:
            counts.append(
                f"已选 {n} · 可见 {n - hidden - folded} · 筛选隐藏 {hidden} · 折叠 {folded}"
            )
        if self.pending:
            counts.append(f"{len(self.pending)} 项待选操作")
        if self.snapshot["skipped"]:
            counts.append(f"跳过 {self.snapshot['skipped']} 项")
        self.summary = "   ·   ".join(counts)
        self.removals.setText(
            f"永久删除 {sum(removed.values())} 项，共 {copies} 份" if copies else ""
        )
        self.info.setText(
            self.summary
            or (
                "勾选要恢复的规则。"
                if kind == "rules" and self.items
                else "回车选择操作，空格切换勾选，Ctrl+C 复制当前项。"
                if self.items and not copies
                else ""
                if copies
                else "当前范围没有可处理的差异。"
            )
        )
        self.go.setText(("恢复双向同步" if kind == "rules" else "执行所选操作") + f"（{n}）")
        self.go.setAccessibleDescription(self.summary + " " + self.removals.text())
        self.go.setEnabled(bool(n) and not self.pending)
        for mode, btn in self.review_buttons.items():
            active = mode == self.filter_mode
            amount = n if mode == "selected" else len(self.risky)
            label = "查看已选" if mode == "selected" else "只看较早"
            btn.setText("返回全部" if active else f"{label} {amount}")
            btn.setVisible(bool(amount) or active)
        self.show_current()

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
        msg = [self.summary] if self.summary else []
        self.applied_summary = "已执行并复查 · " + " · ".join(
            value for value in (self.actions_text, self.removals.text()) if value
        )
        if self.direction_text:
            msg.append(self.direction_text)
        if snap["kind"] == "rules":
            msg.append("只解除勾选的保留规则，不会立刻复制或删除内容。")
        else:
            if any(a in manual.KEEP for a in choices.values()):
                msg.append(
                    "只保留指定设备的现有内容，另一端独有的内容也会删除。可在「单端保留管理」解除规则。"
                )
            if any(snap["rows"][k].get("older_pair") for k in choices):
                msg.append("旧对话只改名称和项目，两边的聊天正文各自保留。")
            if self.direction_text:
                msg.append("按所选来源写入。覆盖和删除均不留备份。")
            elif deletes:
                msg.append("删除不留备份。")
        need = manual.receivers(snap["kind"], choices, snap["rows"])
        if need:
            msg.append(
                ("等待退出后继续，请退出" if wait else "请先退出")
                + "、".join(LABEL[s] for s in sorted(need))
                + "的 Codex。"
            )
        for key in choices:
            if key in self.risky:
                msg.append(manual.risk_notice(snap["kind"], snap["rows"][key], choices[key]))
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
