"""Grouped Codex scan results. All choices refer to the original plan indices."""

import time
from datetime import date, timedelta
from html import escape

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from appearance import EmptyState, Picker, button, tone
from sync import LABEL, size


def group_name(row):
    if row["kind"] == "聊天" and not row["choices"]:
        return "暂时跳过"
    if row["kind"] != "聊天":
        return row["kind"]
    project = row["project"]
    return "项目 · " + project if project and project != "无项目" else "无项目"


def chat_meta(row, action):
    stamp = time.localtime(row["date"]) if row["date"] else None
    when = time.strftime("%m-%d %H:%M", stamp) if stamp else "—"
    if stamp:
        age = date.today() - date(*stamp[:3])
        if age in (timedelta(), timedelta(days=1)):
            when = ("今天 " if age.days == 0 else "昨天 ") + time.strftime("%H:%M", stamp)
    notes = [time.strftime("%Y-%m-%d %H:%M", stamp)] if stamp else []
    if row["kind"] == "聊天" and row["project"]:
        notes.append(row["project"])
    jobs = row["choices"].get(action, []) if row["kind"] == "聊天" else []
    amount = "—"
    if jobs and jobs[0].get("metadata_only"):
        amount = (
            "仅归属"
            if jobs[0].get("project_only")
            else "名称与归属"
            if "project" in jobs[0]
            else "仅改名"
        )
    elif jobs and all("bytes" in job["src"] for job in jobs):
        amount = size(sum(job["src"]["bytes"] for job in jobs))
        notes.extend(LABEL[j["side"]] + "会话文件 " + size(j["src"]["bytes"]) for j in jobs)
    return when, amount, notes


class Selection(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.actions = {}
        self.items = []
        self.groups = {}
        self.search_text = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        filters = QHBoxLayout()
        layout.addLayout(filters)
        self.find = QLineEdit()
        self.find.setClearButtonEnabled(True)
        self.find.setPlaceholderText("搜索项目、对话标题或文件名")
        self.find.textChanged.connect(self.filter_rows)
        filters.addWidget(self.find, 1)
        self.kind = Picker()
        self.kind.addItems(["全部类型", "聊天", "规则", "技能", "记忆笔记", "完整记忆"])
        self.direction = Picker()
        self.direction.addItems(
            ["全部方向", "台式机 → 笔记本", "笔记本 → 台式机", "待选方向", "跳过"]
        )
        for combo in (self.kind, self.direction):
            combo.currentIndexChanged.connect(self.filter_rows)
            filters.addWidget(combo)
        for text, on in [("全选可见", True), ("取消可见", False)]:
            b = button(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _, value=on: self.choose(value))
            b.setToolTip("仅操作展开且符合筛选条件的条目。全选时跳过完整记忆和未指定方向的冲突。")
            filters.addWidget(b)

        self.fold = button("收起全部")
        self.fold.setAutoDefault(False)
        self.fold.clicked.connect(self.toggle_all)
        filters.addWidget(self.fold)
        tree = self.tree = QTreeWidget()
        layout.addWidget(tree, 1)
        tree.setHeaderLabels(["项目 / 内容", "最近更新", "会话大小", "差异", "同步方向"])
        tree.headerItem().setToolTip(2, "显示来源对话的文件大小。实际传输量可能不同。")
        tree.setStyleSheet("QTreeWidget::item {height: 40px}")
        tree.setIndentation(18)
        tree.setUniformRowHeights(True)
        tree.setTextElideMode(Qt.ElideRight)
        tree.setExpandsOnDoubleClick(False)
        tree.header().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for column, width in enumerate((122, 102, 188, 180), 1):
            tree.setColumnWidth(column, width)
        tree.itemClicked.connect(self._toggle_group)
        tree.itemChanged.connect(self._update_counts)
        tree.itemExpanded.connect(self.fold_label)
        tree.itemCollapsed.connect(self.fold_label)
        self.empty = EmptyState(tree, "扫描后可核对 Codex 内容", "terminal")

    def _toggle_group(self, item, column):
        if item.childCount():
            item.setExpanded(not item.isExpanded())

    def clear(self):
        self.set_plan({"rows": []})
        self.empty.setText("扫描后可核对 Codex 内容")

    def set_plan(self, plan):
        with (
            QSignalBlocker(self.tree),
            QSignalBlocker(self.find),
            QSignalBlocker(self.kind),
            QSignalBlocker(self.direction),
        ):
            self.find.clear()
            self.kind.setCurrentIndex(0)
            self.direction.setCurrentIndex(0)
            self.tree.clear()
            self.items.clear()
            self.actions.clear()
            self.groups.clear()
            self.search_text.clear()
            self.rows = plan["rows"]
            for i, row in enumerate(self.rows):
                name = group_name(row)
                if name not in self.groups:
                    group = QTreeWidgetItem(self.tree)
                    group.setFirstColumnSpanned(True)
                    group.setExpanded(True)
                    group.setBackground(0, QColor("#" + tone(4)[1]))
                    font = group.font(0)
                    font.setBold(True)
                    group.setFont(0, font)
                    self.groups[name] = group
                self._add_row(i, row, self.groups[name])
            if "暂时跳过" in self.groups:
                last = self.groups["暂时跳过"]
                self.tree.addTopLevelItem(
                    self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(last))
                )
                last.setFirstColumnSpanned(True)
                last.setExpanded(False)
        self.fold_label()
        self.filter_rows()

    def _add_row(self, i, row, group):
        opts = row["choices"]
        action = next(iter(opts)) if len(opts) == 1 else ""
        self.actions[i] = action
        when, amount, notes = chat_meta(row, action)
        item = QTreeWidgetItem(
            group, [row["title"], when, amount, row["status"], action or ("" if opts else "跳过")]
        )
        self.items.append(item)
        self.search_text.append(
            " ".join(row[key] for key in ("title", "project", "status", "tip")).casefold()
        )
        tip = [row["title"], *notes, row["status"], row["tip"]]
        tooltip = (
            "<qt>"
            + "<br>".join(escape(line).replace("\n", "<br>") for line in dict.fromkeys(tip) if line)
            + "</qt>"
        )
        for col in range(self.tree.columnCount()):
            item.setToolTip(col, tooltip)
        warn = len(opts) > 1 or row["kind"] == "完整记忆"
        ink = QColor("#" + tone(4 if not opts else 3 if warn else 0)[0])
        moving = row["kind"] == "聊天" and any(
            "project" in j for jobs in opts.values() for j in jobs
        )
        item.setForeground(3, QColor("#" + tone(2)[0]) if moving else ink)
        item.setForeground(4, QColor("#" + tone(1)[0]) if action.startswith("笔记本") else ink)
        if action:
            checked = row["checked"] and row["kind"] != "完整记忆"
            item.setCheckState(0, Qt.Checked if checked else Qt.Unchecked)
        else:
            item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
        if len(opts) > 1:
            combo = Picker()
            combo.addItem("跳过，选择方向")
            combo.addItems(list(opts))
            combo.currentIndexChanged.connect(lambda index: self._decide(i, index))
            self.tree.setItemWidget(item, 4, combo)

    def _decide(self, i, index):
        item = self.items[i]
        combo = self.tree.itemWidget(item, 4)
        self.actions[i] = combo.currentText() if index else ""
        with QSignalBlocker(self.tree):
            status = self.rows[i]["status"]
            item.setText(3, status.replace("，请选方向", "") if index else status)
            item.setText(2, chat_meta(self.rows[i], self.actions[i])[1])
            if index:
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(0, Qt.Checked)
            else:
                item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                item.setData(0, Qt.CheckStateRole, None)
        self.filter_rows()

    def filter_rows(self):
        term = self.find.text().strip().casefold()
        with QSignalBlocker(self.tree):
            for i, row in enumerate(self.rows):
                direction = self.actions[i] or ("待选方向" if row["choices"] else "跳过")
                if direction.startswith("用") and direction.endswith(("名称", "归属")):
                    source = row["choices"][direction][0]["side"]
                    direction = "台式机 → 笔记本" if source == "desktop" else "笔记本 → 台式机"
                match = (
                    (not self.kind.currentIndex() or row["kind"] == self.kind.currentText())
                    and (
                        not self.direction.currentIndex()
                        or direction == self.direction.currentText()
                    )
                    and term in self.search_text[i]
                )
                self.items[i].setHidden(not match)
            if (term or self.direction.currentText() == "跳过") and "暂时跳过" in self.groups:
                self.groups["暂时跳过"].setExpanded(True)
        self.fold_label()
        self._update_counts()

    def _update_counts(self):
        matched = 0
        with QSignalBlocker(self.tree):
            for name, group in self.groups.items():
                matches = [
                    group.child(i)
                    for i in range(group.childCount())
                    if not group.child(i).isHidden()
                ]
                matched += len(matches)
                group.setHidden(not matches)
                picked = sum(item.checkState(0) == Qt.Checked for item in matches)
                group.setText(0, f"{name}    ·    {len(matches)} 项    ·    已选 {picked}")
        self.empty.setText("没有符合筛选条件的条目" if self.rows else "当前范围没有可列出的项目")
        self.empty.setVisible(not matched)
        self.changed.emit()

    def choose(self, on):
        with QSignalBlocker(self.tree):
            for i, item in enumerate(self.items):
                if not self.actions[i] or item.isHidden() or not item.parent().isExpanded():
                    continue
                if on and self.rows[i]["kind"] == "完整记忆":
                    continue
                item.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
        self._update_counts()

    def selected(self):
        return [
            (i, row, row["choices"][self.actions[i]])
            for i, row in enumerate(self.rows)
            if self.actions[i] and self.items[i].checkState(0) == Qt.Checked
        ]

    def hidden_count(self):
        return sum(self.items[i].isHidden() for i, _, _ in self.selected())

    def toggle_all(self):
        if any(g.isExpanded() for g in self.groups.values()):
            self.tree.collapseAll()
        else:
            self.tree.expandAll()
        self.fold_label()

    def fold_label(self, *_):
        self.fold.setText(
            "收起全部" if any(g.isExpanded() for g in self.groups.values()) else "展开全部"
        )
