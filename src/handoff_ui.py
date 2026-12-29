"""Read-only desktop review and explicit conflict decisions for a device switch."""

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHeaderView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import file_changes as fc
from appearance import Picker, label, tone
from file_view import path_lines
from handoff import pending_git
from sync import LABEL, latest_source, size

CHOICES = {
    "skip": "暂时跳过",
    "latest": "采用较新版本",
    "desktop": "以台式机为准",
    "laptop": "以笔记本为准",
    "both": "保留两份",
    "restore": "恢复缺失文件",
    "remove": "同步删除（永久）",
}


def desc(s):
    return LABEL[s] + " → " + LABEL["laptop" if s == "desktop" else "desktop"]


def summary(info):
    if not info:
        return "缺失"
    return time.strftime("%m-%d %H:%M", time.localtime(info[2] / 1e9)) + " · " + size(info[1])


def has_work(p):
    return bool(
        p
        and (
            p["ops"]
            or p["dirs"]
            or p.get("moves")
            or any(pending_git(x) for x in p["git"].values())
            or any(p.get("base", {}).get(k) != v for k, v in p["equal"].items())
        )
    )


def detail_lines(p, actions):
    lines = []
    for repo, row in p["git"].items():
        if not pending_git(row):
            continue
        lines.append("Git · " + repo + " → main")
        for s, x in row.items():
            for key, sha in x.get("changes", {}).items():
                lines.append("  " + LABEL[s] + (" 删除 " if sha == "deleted" else " 提交 ") + key)
            if x.get("rules"):
                lines.append("  " + LABEL[s] + " 更新 .gitignore")
    lines.extend(fc.describe(p, *move) for move in p.get("moves", ()))
    lines.extend(desc(s) + " · " + k for k, s in p["ops"])
    lines.extend("新建目录 · " + LABEL[s] + " · " + k for k, s in p["dirs"])
    lines.extend(CHOICES[v] + " · " + k for k, v in actions.items())
    return lines


class DesktopReview(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 8, 0, 0)
        self.hint = label("", "sub")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)
        self.tree = t = QTreeWidget()
        v.addWidget(t, 1)
        t.setHeaderLabels(["范围 / 文件", "台式机", "笔记本", "操作"])
        t.header().setStretchLastSection(False)
        t.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col, n in [(1, 163), (2, 163), (3, 184)]:
            t.setColumnWidth(col, n)
        t.setTextElideMode(Qt.ElideMiddle)
        t.setUniformRowHeights(True)
        t.setStyleSheet("QTreeWidget::item {height: 39px}")
        self.clear()

    def clear(self):
        self.picks = {}
        self.entries = {}
        self.tree.clear()
        self.hint.clear()

    def actions(self):
        return {k: b.currentData() for k, b in self.picks.items() if b.currentData() != "skip"}

    def locate(self, keys):
        """Cycle through the current decisions without resetting any picker."""
        rows = [self.entries[k] for k in keys if k in self.entries]
        if not rows:
            return
        current = self.tree.currentItem()
        row = rows[(rows.index(current) + 1) % len(rows)] if current in rows else rows[0]
        row.parent().setExpanded(True)
        self.tree.setCurrentItem(row)
        self.tree.scrollToItem(row, QTreeWidget.PositionAtCenter)
        self.tree.setFocus()

    def group(self, title, n, expand=False):
        row = QTreeWidgetItem(self.tree, [title + "   " + str(n)])
        font = row.font(0)
        font.setBold(True)
        row.setFont(0, font)
        row.setFirstColumnSpanned(True)
        row.setBackground(0, QColor("#" + tone(4)[1]))
        row.setExpanded(expand)
        return row

    def show_plan(self, p):
        self.clear()
        scope = "、".join("桌面散放文件" if k == "." else k for k in p["selected"]) or "全部目录"
        self.hint.setToolTip(scope)
        self.hint.setText(
            "检查范围  "
            + scope[:58]
            + ("…" if len(scope) > 58 else "")
            + "    ·    冲突默认跳过，红色删除项可改为跳过或恢复。"
        )
        proposed = set(p.get("removals", ()))
        for text, keys, color in [
            ("冲突", p["conf"], "#" + tone(3)[0]),
            ("单边删除", p["deleted"], "#" + tone(5)[0]),
        ]:
            if not keys:
                continue
            parent = self.group(text, len(keys), True)
            parent.setForeground(0, QColor(color))
            for k in keys:
                row = QTreeWidgetItem(
                    parent, [k, *[summary(p["files"][s].get(k)) for s in LABEL], ""]
                )
                row.setToolTip(0, k)
                b = Picker()
                for value, name in CHOICES.items():
                    if value != "skip" and (text == "单边删除") != (value in ("remove", "restore")):
                        continue
                    if value == "latest" and not latest_source(p["files"], k):
                        continue
                    b.addItem(name, value)
                if k in proposed:
                    b.setCurrentIndex(b.findData("remove"))
                    row.setForeground(0, QColor(color))
                self.tree.setItemWidget(row, 3, b)
                self.picks[k] = b
                self.entries[k] = row
                b.currentIndexChanged.connect(lambda *_: self.changed.emit())
        if p.get("moves"):
            parent = self.group("改名与移动", len(p["moves"]), True)
            for old, new, side in p["moves"]:
                amounts = ["", ""]
                if fc.changed(p, old, new, side):
                    amounts = [size(p["files"][s][new if s == side else old][1]) for s in LABEL]
                title, folder = path_lines(new, old)
                row = QTreeWidgetItem(
                    parent, [title, *amounts, fc.action(p, old, new, side) + " · " + desc(side)]
                )
                row.setToolTip(0, fc.describe(p, old, new, side))
        files = p["ops"]
        dirs = p["dirs"]
        if files or dirs:
            parent = self.group(
                "文件与目录", len(files) + len(dirs), not self.picks and len(files) + len(dirs) < 8
            )
            for k, s in files:
                row = QTreeWidgetItem(
                    parent,
                    [
                        k,
                        *[size(p["files"][t][k][1]) if k in p["files"][t] else "—" for t in LABEL],
                        desc(s),
                    ],
                )
                row.setToolTip(0, k)
            for k, dest in dirs:
                row = QTreeWidgetItem(parent, [k + "/", "", "", "新建到" + LABEL[dest]])
                row.setToolTip(0, k)
        if p["git"]:
            parent = self.group("Git 仓库", len(p["git"]), True)
            for repo, pair in p["git"].items():
                states = [(pair.get(s, {}).get("head") or "—")[:7] for s in LABEL]
                pending = pending_git(pair)
                action = (
                    "需核对"
                    if any(x.get("err") or x.get("error") for x in pair.values())
                    else "同步 main"
                    if pending
                    else "已对齐"
                )
                item = QTreeWidgetItem(parent, [repo, *states, action])
                for side, x in pair.items():
                    for k, value in x.get("changes", {}).items():
                        row = QTreeWidgetItem(
                            item,
                            [
                                k,
                                "",
                                "",
                                LABEL[side] + (" · 删除" if value == "deleted" else " · 提交"),
                            ],
                        )
                        row.setToolTip(0, k)
                    if x.get("rules"):
                        QTreeWidgetItem(item, [".gitignore", "", "", LABEL[side] + " · 更新规则"])
                item.setExpanded(item.childCount() < 5)
        if p["errors"] or p.get("blocked"):
            msgs = p["errors"] + ["受保护路径 · " + k for k in p.get("blocked", [])]
            parent = self.group("扫描提示", len(msgs), True)
            for message in msgs:
                row = QTreeWidgetItem(parent, [message])
                row.setFirstColumnSpanned(True)
                row.setToolTip(0, message)
        if not self.tree.topLevelItemCount():
            QTreeWidgetItem(self.tree, ["所选桌面目录已对齐"])
