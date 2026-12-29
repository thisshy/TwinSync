"""Conflict choices are plain values. Large tables create editors on demand."""

import time

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from appearance import Picker, tone
from sync import LABEL, latest_source, size

ACTIONS = {
    "skip": "暂时跳过",
    "latest": "以修改时间最新的为准",
    "desktop": "以台式机为准",
    "laptop": "以笔记本为准",
    "both": "保留两份",
    "restore": "恢复缺失文件",
    "remove": "同步删除（永久）",
}


class ConflictTable(QTableWidget):
    changed = Signal()

    def __init__(self):
        super().__init__(0, 5)
        self.setHorizontalHeaderLabels(
            ["勾选 / 状态", "文件路径", "台式机 · 修改时间", "笔记本 · 修改时间", "处理方式"]
        )
        self.setAccessibleName("冲突与单边删除，空格勾选，回车选择处理方式")
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(51)
        head = self.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        head.setSectionResizeMode(QHeaderView.Interactive)
        head.setSectionResizeMode(1, QHeaderView.Stretch)
        for col, width in ((0, 143), (2, 162), (3, 162), (4, 204)):
            self.setColumnWidth(col, width)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.picks = {}
        self.clear_plan()
        self.cellClicked.connect(self.edit_action)
        self.itemChanged.connect(self.edited)

    def clear_plan(self):
        with QSignalBlocker(self):
            self.picks.clear()
            self.methods = {}
            self.keys = []
            self.deleted = set()
            self.files = {}
            self.setRowCount(0)

    def load(self, plan, ignored):
        self.clear_plan()
        self.files = plan["files"]
        self.keys = list(plan["conf"]) + list(plan["deleted"])
        self.deleted = set(plan["deleted"])
        proposed = set(plan.get("removals", ()))
        with QSignalBlocker(self):
            self.setRowCount(len(self.keys))
            for i, key in enumerate(self.keys):
                self.picks[key] = None
                self.methods[key] = "remove" if key in proposed else "skip"
                item = QTableWidgetItem()
                selected = key in proposed and key not in ignored
                item.setCheckState(Qt.Checked if selected else Qt.Unchecked)
                self.setItem(i, 0, item)
                name = QTableWidgetItem("  " + key + "  ")
                name.setToolTip(key)
                self.setItem(i, 1, name)
                for col, side in enumerate(("desktop", "laptop"), 2):
                    meta = self.files[side].get(key)
                    part = QTableWidgetItem("  缺失")
                    if meta:
                        sec, ns = divmod(meta[2], 10**9)
                        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sec))
                        part.setText(f"  {stamp[5:]}\n  {size(meta[1])} · {meta[0][:7]}")
                        part.setToolTip(f"{stamp}.{ns:09d}\n{size(meta[1])} · {meta[0]}")
                    self.setItem(i, col, part)
                self.setItem(i, 4, QTableWidgetItem())
                if len(self.keys) <= 8:
                    self.ensure_picker(i)
                self.paint_row(i)

    def available(self, key, method):
        if method == "skip":
            return True
        if key in self.deleted:
            return method in ("remove", "restore")
        if method in LABEL:
            return key in self.files[method]
        return method in ("latest", "both") and all(key in self.files[s] for s in LABEL)

    def ensure_picker(self, i):
        key = self.keys[i]
        if (pick := self.picks[key]) is None:
            pick = Picker()
            pick.setAccessibleName("处理方式 · " + key)
            for method, name in ACTIONS.items():
                if self.available(key, method):
                    pick.addItem(name, method)
            pick.setCurrentIndex(pick.findData(self.methods[key]))
            self.picks[key] = pick
            self.setCellWidget(i, 4, pick)
            pick.currentIndexChanged.connect(lambda: self.choose(i, pick.currentData()))
        return pick

    def edit_action(self, i, col):
        if col == 4 and self.isEnabled() and 0 <= i < len(self.keys):
            box = self.ensure_picker(i)
            box.setFocus()
            box.showPopup()

    def keyPressEvent(self, event):
        i = self.currentRow()
        if i >= 0 and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_F4):
            self.edit_action(i, 4)
        elif i >= 0 and event.key() == Qt.Key_Space:
            cell = self.item(i, 0)
            cell.setCheckState(Qt.Unchecked if cell.checkState() == Qt.Checked else Qt.Checked)
        else:
            super().keyPressEvent(event)

    def edited(self, item):
        if item.column() == 0:
            with QSignalBlocker(self):
                self.paint_row(item.row())
            self.changed.emit()

    def paint_row(self, i):
        key = self.keys[i]
        method = self.methods[key]
        item = self.item(i, 0)
        checked = item.checkState() == Qt.Checked
        text = "单边删除" if key in self.deleted else "冲突"
        color = 3
        if checked:
            if method in ("restore", "remove"):
                desktop = key in self.files["desktop"]
                if method == "remove":
                    text = "删除 · " + ("台式机" if desktop else "笔记本")
                    color = 5
                else:
                    text = "恢复至" + ("笔记本" if desktop else "台式机")
                    color = 0
            elif method == "both":
                text, color = "保留两份", 0
            elif method != "skip":
                src = latest_source(self.files, key) if method == "latest" else method
                if src:
                    text = "台式 → 笔记本" if src == "desktop" else "笔记本 → 台式"
                    color = 0 if src == "desktop" else 1
                else:
                    text = "同时间 · 跳过"
        item.setText("  " + text + "  ")
        item.setToolTip(text + " · " + key)
        item.setForeground(QColor("#" + tone(color)[0]))
        action = self.item(i, 4)
        action.setText("  " + ACTIONS[method] + "     ▾")
        action.setToolTip(ACTIONS[method] + " · 点击或按回车选择")
        action.setForeground(QColor("#" + tone(color if checked else 4)[0]))
        if self.picks[key] is not None:
            self.picks[key].setAccessibleDescription(text)

    def recolor(self):
        with QSignalBlocker(self):
            for i in range(len(self.keys)):
                self.paint_row(i)

    def choose(self, i, method, *, notify=True):
        key = self.keys[i]
        if not self.available(key, method):
            return
        with QSignalBlocker(self):
            if (pick := self.picks[key]) is not None and pick.currentData() != method:
                with QSignalBlocker(pick):
                    pick.setCurrentIndex(pick.findData(method))
            self.methods[key] = method
            self.item(i, 0).setCheckState(Qt.Unchecked if method == "skip" else Qt.Checked)
            self.paint_row(i)
        if notify:
            self.changed.emit()

    def selection(self):
        actions = {}
        checked = []
        for i, key in enumerate(self.keys):
            if self.item(i, 0).checkState() != Qt.Checked:
                continue
            checked.append(i)
            method = self.methods[key]
            if method != "skip" and (method != "latest" or latest_source(self.files, key)):
                actions[key] = method
        return checked, actions

    def tick_all(self, on):
        with QSignalBlocker(self):
            for i in range(len(self.keys)):
                self.item(i, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)
                self.paint_row(i)
        self.changed.emit()
