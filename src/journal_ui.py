"""Expandable history for operations started on this device."""

from html import escape
from sqlite3 import Error as DatabaseError

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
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
from appearance import EmptyState, Picker, button, label, mark, recolor_buttons, tone

PAGE = 250


def color(item):
    status = item.text(1)
    index = {"成功": 0, "失败": 5, "部分完成": 3, "跳过": 3}.get(status, 4)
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
        self.search.setAccessibleName("搜索文件、项目或对话标题")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索文件、项目或对话标题")
        self.search.setMinimumWidth(165)
        head.addWidget(self.search, 2)
        self.outcome = Picker()
        self.outcome.setAccessibleName("按结果筛选明细")
        self.outcome.addItems(["全部结果", "失败或跳过", "失败", "跳过"])
        head.addWidget(self.outcome)
        old = button("旧版日志", "history")
        old.setAutoDefault(False)
        old.clicked.connect(self.legacy)
        head.addWidget(old)
        layout.addWidget(
            label(
                "仅记录本机发起的操作。展开查看明细，选择失败或跳过的记录可查看核对方法。",
                "small",
            )
        )
        tree = self.tree = QTreeWidget()
        self.empty = EmptyState(tree, "还没有同步记录", "history")
        tree.setHeaderLabels(["开始时间 / 操作", "结果", "同步类型 / 方向", "统计 / 明细"])
        tree.setAccessibleName("同步历史。右方向键展开，左方向键收起，Ctrl+C 复制所选行")
        tree.setUniformRowHeights(True)
        tree.setExpandsOnDoubleClick(False)
        tree.header().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        tree.setTextElideMode(Qt.ElideMiddle)
        for col, width in enumerate((205, 95, 157)):
            tree.setColumnWidth(col, width)
        tree.itemExpanded.connect(self.expand)
        tree.itemClicked.connect(self.clicked)
        tree.itemActivated.connect(self.activate)
        tree.currentItemChanged.connect(self.inspect)
        copy = QShortcut(QKeySequence.Copy, tree)
        copy.setContext(Qt.WidgetShortcut)
        copy.activated.connect(self.copy_row)
        layout.addWidget(tree, 1)
        self.detail = QLineEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("所选行完整内容")
        layout.addWidget(self.detail)
        self.guide = label("", "small")
        self.guide.setWordWrap(True)
        layout.addWidget(self.guide)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.count = label("", "sub")
        self.count.setWordWrap(True)
        foot.addWidget(self.count, 1)
        self.copy = button("复制所选行")
        self.copy.setToolTip("复制当前记录或明细（Ctrl+C）")
        self.copy.setAutoDefault(False)
        self.copy.clicked.connect(self.copy_row)
        foot.addWidget(self.copy)
        close = button("关闭")
        close.clicked.connect(self.accept)
        close.setAutoDefault(False)
        foot.addWidget(close)
        recolor_buttons(self)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.delay.start(230))
        self.outcome.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.delay.stop()
        self.tree.clear()
        self.inspect(None)
        self.empty.hide()
        self.query = self.search.text().strip()
        self.status = self.outcome.currentText() if self.outcome.currentIndex() else ""
        filtered = self.query or self.status
        try:
            rows = journal.runs(self.query, self.status)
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
                + ("  ·  明细按条件筛选，统计为整次操作" if filtered else "")
            )
            first = self.tree.topLevelItem(0)
            first.setExpanded(True)
            self.tree.setCurrentItem(first)
        else:
            self.empty.setText("没有匹配的记录" if filtered else "还没有同步记录")
            self.empty.show()
            self.count.setText(
                "没有匹配的记录" if filtered else "暂无按次记录，可在旧版日志中查看过往操作。"
            )

    def inspect(self, item, *_):
        valid = item is not None and item.data(0, Qt.UserRole) != "more"
        self.copy.setText("复制所选行")
        self.copy.setEnabled(valid)
        self.detail.setVisible(valid)
        self.guide.hide()
        if not valid:
            return
        self.detail.setText("  ·  ".join(item.text(i) for i in range(4) if item.text(i)))
        self.detail.setCursorPosition(0)
        skipped = item.parent() is None and "跳过" in item.text(3)
        if item.text(1) not in ("失败", "部分完成", "跳过") and not skipped:
            return
        title = (item.parent() or item).text(2)
        kind = item.text(0)
        for name in ("晴历", "知己", "Codex", "手动同步"):
            if name in kind or name in title:
                action = f"从主窗口打开「{name}」，重新检查当前版本和方向。"
                break
        else:
            action = "回到主窗口重新扫描，核对当前差异和方向。"
        self.guide.setText("重新核对    " + action)
        self.guide.show()

    def copy_row(self):
        if self.copy.isEnabled():
            QApplication.clipboard().setText(self.detail.text())
            self.copy.setText("已复制")

    def activate(self, item, column):
        if item.data(0, Qt.UserRole) == "more":
            self.clicked(item, column)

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
                item.data(0, Qt.UserRole), item.childCount(), PAGE + 1, self.query, self.status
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
