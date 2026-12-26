"""Expandable history for operations started on this device."""

from html import escape
from sqlite3 import Error as DatabaseError

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

import core as c
import journal
from appearance import EmptyState, button, label, mark, recolor_buttons, tone

PAGE = 250


def color(item):
    status = item.text(1)
    index = 0 if status == "成功" else 3 if status in ("失败", "部分完成") else 4
    item.setForeground(1, QColor("#" + tone(index)[0]))


class HistoryDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("本机同步历史")
        self.resize(940, 570)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        head = QHBoxLayout()
        layout.addLayout(head)
        head.addWidget(mark("history"))
        head.addWidget(label("本机同步历史", "h"))
        head.addStretch()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索文件、项目或对话标题")
        self.search.setMinimumWidth(265)
        head.addWidget(self.search)
        old = button("旧版日志", "history")
        old.setAutoDefault(False)
        old.clicked.connect(self.legacy)
        head.addWidget(old)
        layout.addWidget(
            label(
                "仅显示从本机发起的操作。展开记录可查看各项结果，悬停在时间上可查看结束时间。",
                "small",
            )
        )
        tree = self.tree = QTreeWidget()
        self.empty = EmptyState(tree, "还没有同步记录", "history")
        tree.setHeaderLabels(["开始时间 / 操作", "结果", "同步类型 / 方向", "统计 / 明细"])
        tree.setUniformRowHeights(True)
        tree.setExpandsOnDoubleClick(False)
        tree.header().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        tree.setTextElideMode(Qt.ElideMiddle)
        for col, width in enumerate((205, 95, 157)):
            tree.setColumnWidth(col, width)
        tree.itemExpanded.connect(self.expand)
        tree.itemClicked.connect(self.clicked)
        layout.addWidget(tree, 1)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.count = label("", "sub")
        foot.addWidget(self.count)
        foot.addStretch()
        close = button("关闭")
        close.clicked.connect(self.accept)
        close.setAutoDefault(False)
        foot.addWidget(close)
        recolor_buttons(self)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.delay.start(230))
        self.refresh()

    def refresh(self):
        self.delay.stop()
        self.tree.clear()
        self.empty.hide()
        self.query = self.search.text().strip()
        try:
            rows = journal.runs(self.query)
        except (DatabaseError, OSError):
            self.count.setText("暂时无法读取同步历史，可查看旧版日志。")
            return
        for row in rows:
            item = QTreeWidgetItem(
                self.tree, [row["started"], row["status"], row["title"], row["summary"]]
            )
            item.setData(0, Qt.UserRole, row["id"])
            item.setToolTip(0, "开始  " + row["started"] + "\n结束  " + row["ended"])
            item.setToolTip(3, row["summary"])
            if row["expandable"]:
                item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            for col in range(4):
                item.setBackground(col, QColor("#" + tone(4)[1]))
            color(item)
        if rows:
            self.count.setText(
                f"共 {len(rows)} 次同步"
                + ("  ·  仅展示匹配的明细，统计为整次操作" if self.query else "")
            )
            self.tree.topLevelItem(0).setExpanded(True)
        else:
            self.empty.setText("没有匹配的记录" if self.query else "还没有同步记录")
            self.empty.show()
            self.count.setText(
                "没有匹配的记录" if self.query else "暂无按次记录，可在旧版日志中查看过往操作。"
            )

    def clicked(self, item, column):
        if item.parent() is None:
            item.setExpanded(not item.isExpanded())
        elif item.data(0, Qt.UserRole) == "more":
            parent = item.parent()
            parent.takeChild(parent.indexOfChild(item))
            self.load(parent)

    def expand(self, item):
        if not item.childCount():
            self.load(item)

    def load(self, item):
        try:
            rows = journal.details(
                item.data(0, Qt.UserRole), item.childCount(), PAGE + 1, self.query
            )
        except (DatabaseError, OSError):
            self.count.setText("暂时无法读取明细，请重新打开历史。")
            return
        for row in rows[:PAGE]:
            child = QTreeWidgetItem(
                item, [row["kind"], row["status"], row["direction"], row["name"]]
            )
            child.setToolTip(3, "<p>" + escape(row["name"]) + "</p>")
            color(child)
        if len(rows) > PAGE:
            more = QTreeWidgetItem(item, ["加载更多明细…"])
            more.setData(0, Qt.UserRole, "more")
            more.setForeground(0, QColor("#" + tone(1)[0]))

    def legacy(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("旧版日志")
        dialog.resize(810, 500)
        box = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        try:
            text.setPlainText(c.history() or "暂无记录")
        except (OSError, UnicodeError):
            text.setPlainText("无法读取旧版日志。")
        box.addWidget(text)
        text.moveCursor(QTextCursor.End)
        dialog.exec()
        dialog.deleteLater()
