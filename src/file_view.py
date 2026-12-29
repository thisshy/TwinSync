"""File preview. A checkbox always belongs to a stable path, never a screen row."""

import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache
from html import escape
from pathlib import PurePosixPath

from PySide6.QtCore import QRect, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QMessageBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
)

import core as c
import file_changes as fc
from appearance import icon, tone
from folder_roots import display as display_path
from sync import LABEL, size

DATA = Qt.UserRole
GROUP = Qt.UserRole + 1
TITLE = Qt.UserRole + 2
GROUP_LIMIT = 20
BADGES = {
    "新增": 0,
    "直接覆盖": 1,
    "新建目录": 3,
    "改名": 2,
    "移动": 2,
    "改名并更新": 2,
    "移动并更新": 2,
}
DOCUMENTS = {
    "pdf": ("PDF", "#cd4149"),
    "doc docx": ("W", "#2664bf"),
    "xls xlsx csv": ("X", "#148451"),
    "ppt pptx": ("P", "#d65527"),
    "tex bib": ("T", "#007b88"),
    "py ipynb": ("Py", "#3970a4"),
    "zip rar 7z": ("ZIP", "#8460bd"),
    "md txt": ("T", "#5d7893"),
}
TYPES = {suffix: badge for group, badge in DOCUMENTS.items() for suffix in group.split()}


@lru_cache(maxsize=128)
def file_icon(ext, kind, dark):
    if kind == 5:
        return icon("folder", "#db9324", 20)
    if kind == 1:
        return icon("picture", "#208e79", 20)
    if ext in ("mp4", "avi", "mkv", "mov", "webm", "wmv"):
        return icon("video", "#8860d5", 20)
    if ext not in TYPES:
        return icon("branch" if kind == 3 else "file", "#" + tone(1 if kind == 3 else 4)[0], 19)
    tag, color = TYPES[ext]
    pix = QPixmap(60, 60)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(3, 2, 54, 56, 9, 9)
    font = QFont("Segoe UI")
    font.setBold(True)
    font.setPixelSize(21 if len(tag) > 2 else 28)
    painter.setFont(font)
    painter.setPen(Qt.white)
    painter.drawText(pix.rect(), Qt.AlignCenter, tag)
    painter.end()
    return QIcon(pix)


def path_lines(key, old):
    folder, _, name = display_path(key).rpartition("/")
    if not old:
        return name, folder
    parent, _, previous = display_path(old).rpartition("/")
    if parent == folder:
        return previous + "  →  " + name, folder
    title = name if name == previous else previous + "  →  " + name
    return title, (parent or "桌面") + "  →  " + (folder or "桌面")


class FilePaint(QStyledItemDelegate):
    def paint(self, painter, option, index):
        label = index.data(TITLE)
        if not label:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        opt.icon = QIcon()
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        r = opt.rect.adjusted(7, 0, -7, 0)
        painter.setClipRect(r)
        painter.setRenderHint(QPainter.Antialiasing)
        if index.column() == 3:
            fg, bg = tone(BADGES.get(label, 4))
            font = QFont(opt.font)
            font.setPixelSize(12)
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            box = QRect(
                r.x(),
                r.center().y() - 11,
                min(r.width(), QFontMetrics(font).horizontalAdvance(label) + 18),
                23,
            )
            painter.setBrush(QColor("#" + bg))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(box, 6, 6)
            painter.setPen(QColor("#" + fg))
            painter.drawText(box, Qt.AlignCenter, label)
        else:
            title, folder, ext, kind = label
            file_icon(ext, kind, bool(QApplication.instance().property("twDark"))).paint(
                painter, QRect(r.left(), r.center().y() - 10, 20, 20)
            )
            r.adjust(29, 0, 0, 0)
            font = QFont(opt.font)
            font.setPixelSize(14)
            font.setWeight(QFont.Medium)
            painter.setFont(font)
            fm = QFontMetrics(font)
            text = fm.elidedText(title, Qt.ElideMiddle, r.width())
            if "  →  " in title and text != title:
                before, after = title.split("  →  ", 1)
                space = max(0, r.width() - fm.horizontalAdvance("  →  "))
                right = min(int(space * 0.64), fm.horizontalAdvance(after))
                text = (
                    fm.elidedText(before, Qt.ElideMiddle, space - right)
                    + "  →  "
                    + fm.elidedText(after, Qt.ElideMiddle, right)
                )
            painter.setPen(opt.palette.text().color())
            painter.drawText(
                r.adjusted(0, 0, 0, -16 if folder else 0), Qt.AlignVCenter | Qt.AlignLeft, text
            )
            if folder:
                font.setPixelSize(12)
                font.setWeight(QFont.Normal)
                painter.setFont(font)
                painter.setPen(QColor("#" + tone(4)[0]))
                painter.drawText(
                    r.adjusted(0, 21, 0, 0),
                    Qt.AlignVCenter | Qt.AlignLeft,
                    QFontMetrics(font).elidedText(folder, Qt.ElideMiddle, r.width()),
                )
        painter.restore()


class FileTotals:
    """Partition selected rows once. A renamed and edited file is still one operation."""

    def __init__(self):
        self.actions = Counter()
        self.sent = Counter()
        self.sizes = Counter()

    def add(self, record, delta):
        _, side, amount, _, action, *_ = record
        self.actions[action] += delta
        if action not in ("改名", "移动", "新建目录"):
            self.sent[side] += delta
            self.sizes[side] += delta * amount

    @property
    def moves(self):
        return self.actions["改名"] + self.actions["移动"]

    @property
    def edited(self):
        return self.actions["改名并更新"] + self.actions["移动并更新"]

    def labels(self):
        result = []
        for key, count in (
            ("新增", self.actions["新增"]),
            ("覆盖", self.actions["直接覆盖"]),
            ("改名或移动", self.moves),
            ("改名或移动并更新", self.edited),
            ("新建目录", self.actions["新建目录"]),
        ):
            if count:
                result.append(f"{key} {count:,}")
        return result


class FileList(QTableWidget):
    changed = Signal()

    def __init__(self):
        super().__init__(0, 4)
        self.setHorizontalHeaderLabels(["方向", "文件名与位置", "大小", "操作"])
        self.setItemDelegate(FilePaint(self))
        self.setShowGrid(False)
        self.setMouseTracking(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setWordWrap(False)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(46)
        head = self.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.Interactive)
        head.setSectionResizeMode(1, QHeaderView.Stretch)
        head.setMinimumSectionSize(78)
        head.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        head.setSectionsClickable(True)
        head.sectionClicked.connect(self.sort_by)
        self.setColumnWidth(0, 164)
        self.setColumnWidth(2, 110)
        self.setColumnWidth(3, 116)
        self.check_press = False
        self.sort_col = -1
        self.reverse = False
        self.grouped = False
        self.collapsed = set()
        self.rows = []
        self.setAccessibleName("文件操作清单，空格切换勾选")
        self._reset_index()
        self.filters = ("", 0, 0, 0)
        self.plan = None
        self.cellClicked.connect(self.toggle)
        self.itemChanged.connect(self.on_check)
        self.cellDoubleClicked.connect(self.locate)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)

    def _reset_index(self):
        # Screen indices are rebuilt from stable path keys after sorting or regrouping.
        self.records = {}
        self.groups = {}
        self.group_stats = {}
        self.folders = {}
        self.marked = set()
        self.visible = set()
        self.hidden_count = 0
        self.totals = FileTotals()

    def clear_plan(self):
        self.plan = None
        self.rows.clear()
        self._reset_index()
        self.clearSpans()
        self.setRowCount(0)

    def load(self, plan, grouped, checks=None):
        self.clear_plan()
        self.plan = plan
        self.grouped = grouped
        self.filters = ("", 0, 0, 0)
        for old, key, side in plan.get("moves", ()):
            amount = plan["files"][side][key][1] if fc.changed(plan, old, key, side) else 0
            self.add(key, side, amount, fc.action(plan, old, key, side), old)
        for key, side in plan["ops"]:
            action = "直接覆盖" if key in plan["files"][fc.PEER[side]] else "新增"
            self.add(key, side, plan["files"][side][key][1], action)
        for key, dst in plan["dirs"]:
            self.add(key, fc.PEER[dst], 0, "新建目录")
        self.rebuild(checks)

    def add(self, key, side, n, action, old=""):
        ext = PurePosixPath(key).suffix.lower().lstrip(".")
        kind = (
            5
            if action == "新建目录"
            else 1
            if ext in ("jpg", "jpeg", "webp", "png", "svg", "gif", "bmp")
            else 2
            if ext in ("docx", "pptx", "xlsx", "pdf", "doc", "ppt", "xls", "odt")
            else 3
            if c.textpath(key)
            else 4
        )
        self.rows.append((key, side, n, kind, action, old, ext))

    def checks(self):
        return {rec[0]: i in self.marked for i, rec in self.records.items()}

    def entries(self):
        return ((i, rec[:4]) for i, rec in self.records.items())

    def checked(self):
        return [(i, rec[:4]) for i, rec in self.records.items() if i in self.marked]

    def recolor(self):
        with QSignalBlocker(self):
            for i, data in self.entries():
                self.item(i, 0).setForeground(
                    QColor("#" + tone(0 if data[1] == "desktop" else 1)[0])
                )
            for i, _ in self.groups.values():
                self.item(i, 0).setBackground(QColor("#" + tone(4)[1]))

    def sort_by(self, col):
        self.reverse = not self.reverse if self.sort_col == col else False
        self.sort_col = col
        self.rebuild()

    def rebuild(self, checks=None):
        if checks is None:
            checks = self.checks()
        focus = self.records.get(self.currentRow())
        scroll = self.verticalScrollBar().value()
        focus_index = None
        with QSignalBlocker(self):
            self.setUpdatesEnabled(False)
            try:
                self.clearSpans()
                self.setRowCount(0)
                self._reset_index()
                groups = defaultdict(list)
                for record in self.rows:
                    groups[(record[0].rpartition("/")[0] or "桌面") if self.grouped else ""].append(
                        record
                    )
                self.setRowCount(len(self.rows) + (len(groups) if self.grouped else 0))
                i = 0
                for group, records in sorted(groups.items(), key=lambda pair: pair[0].casefold()):
                    if self.grouped:
                        self.groups[group] = (i, range(i + 1, i + 1 + len(records)))
                        it = QTableWidgetItem()
                        it.setData(GROUP, group)
                        it.setCheckState(Qt.Checked)
                        it.setToolTip("点击目录展开或收起，勾选框控制整组符合筛选条件的文件")
                        it.setBackground(QColor("#" + tone(4)[1]))
                        font = it.font()
                        font.setBold(True)
                        it.setFont(font)
                        self.setItem(i, 0, it)
                        self.setSpan(i, 0, 1, 4)
                        self.setRowHeight(i, 35)
                        i += 1
                    if self.sort_col >= 0:

                        def sort_key(rec):
                            name = rec[0].rsplit("/", 1)[-1].casefold()
                            return ((rec[1], name), (name, rec[0]), (rec[2], name), (rec[4], name))[
                                self.sort_col
                            ]

                        records.sort(key=sort_key, reverse=self.reverse)
                    for record in records:
                        key, side, n, kind, action, old, ext = record
                        self.records[i] = record
                        if self.grouped:
                            self.folders[i] = group
                        if focus and key == focus[0]:
                            focus_index = i
                        if checks.get(key, True):
                            self.marked.add(i)
                            self.totals.add(record, 1)
                        desc = LABEL[side] + "  →  " + LABEL[fc.PEER[side]]
                        raw = old + "  →  " + key if old else key
                        amount = (
                            "—"
                            if kind == 5
                            else "无需传输"
                            if action in ("改名", "移动")
                            else size(n)
                        )
                        cells = [
                            QTableWidgetItem("  " + x + "  ") for x in (desc, raw, amount, action)
                        ]
                        cells[0].setData(DATA, (key, side, n, kind))
                        cells[0].setForeground(QColor("#" + tone(0 if side == "desktop" else 1)[0]))
                        cells[0].setCheckState(Qt.Checked if i in self.marked else Qt.Unchecked)
                        title, folder = path_lines(key, old)
                        if group and (not old or key.rpartition("/")[0] == old.rpartition("/")[0]):
                            folder = ""
                        cells[1].setData(TITLE, (title, folder, ext, kind))
                        cells[1].setToolTip("<qt>" + escape(raw) + "</qt>")
                        cells[1].setData(GROUP, old)
                        cells[3].setData(TITLE, action)
                        if old:
                            cells[2].setToolTip(
                                "校验新版后移除旧路径"
                                if "更新" in action
                                else "接收端直接改名或移动"
                            )
                        for j, item in enumerate(cells):
                            self.setItem(i, j, item)
                        self.setRowHeight(i, 48 if folder else 38)
                        i += 1
                head = self.horizontalHeader()
                head.setSortIndicatorShown(self.sort_col >= 0)
                if self.sort_col >= 0:
                    head.setSortIndicator(
                        self.sort_col, Qt.DescendingOrder if self.reverse else Qt.AscendingOrder
                    )
            finally:
                self.setUpdatesEnabled(True)
        self.visible = set(self.records)
        self.apply_filter(*self.filters)
        if focus_index is not None:
            self.setCurrentCell(focus_index, 0)
        if scroll:
            self.verticalScrollBar().setValue(scroll)

    def match(self, i):
        key, side, n, t, _, old, _ = self.records[i]
        term, di, kind, weight = self.filters
        return (
            (not term or term in key.casefold() or term in old.casefold())
            and (not di or side == ("desktop" if di == 1 else "laptop"))
            and (not kind or kind == t)
            and (
                not weight
                or (t != 5 and weight == (1 if n < 2**20 else 2 if n < 100 * 2**20 else 3))
            )
        )

    def _group_header(self, name):
        index, _ = self.groups[name]
        matches, amount, checked = self.group_stats[name]
        item = self.item(index, 0)
        if not matches:
            self.setRowHidden(index, True)
            return
        self.setRowHidden(index, False)
        item.setCheckState(
            Qt.Unchecked
            if not checked
            else Qt.Checked
            if checked == len(matches)
            else Qt.PartiallyChecked
        )
        folded = name in self.collapsed and not any(self.filters)
        item.setText(
            ("   ▸    " if folded else "   ▾    ")
            + display_path(name)
            + f"      {len(matches):,} 项   ·   {size(amount)}    ·    已选 {checked:,}"
        )

    def apply_filter(self, *values):
        self.filters = values
        active = any(values)
        wanted = set(self.records) if not active else {i for i in self.records if self.match(i)}
        with QSignalBlocker(self):
            for name, (_, rows) in self.groups.items():
                matched = set(rows).intersection(wanted) if active else set(rows)
                self.group_stats[name] = [
                    matched,
                    sum(self.records[i][2] for i in matched),
                    len(self.marked.intersection(matched)),
                ]
                if not active and name in self.collapsed:
                    wanted.difference_update(matched)
                self._group_header(name)
            for row in self.visible ^ wanted:
                self.setRowHidden(row, row not in wanted)
            self.visible = wanted
            self.hidden_count = len(self.marked) - len(wanted & self.marked)
        self.changed.emit()

    def mousePressEvent(self, event):
        self.check_press = event.position().x() < 26
        super().mousePressEvent(event)

    def toggle(self, i, j):
        if self.item(i, 0).data(DATA) or any(self.filters) or self.check_press:
            return
        name = self.item(i, 0).data(GROUP)
        self.collapsed.symmetric_difference_update({name})
        self.apply_filter(*self.filters)

    def on_check(self, item):
        if item.column() != 0:
            return
        on = item.checkState() == Qt.Checked
        name = item.data(GROUP)
        if name:
            self.select_rows(self.group_stats[name][0], on)
        else:
            self.select_rows((item.row(),), on)

    def select_rows(self, indices, on):
        # Checkbox changes do not alter the filter. Update only their rows and parent groups.
        dirty = set()
        delta = 1 if on else -1
        with QSignalBlocker(self):
            for i in indices:
                if i not in self.records or (i in self.marked) == on:
                    continue
                if on:
                    self.marked.add(i)
                else:
                    self.marked.discard(i)
                self.item(i, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)
                self.totals.add(self.records[i], delta)
                if i not in self.visible:
                    self.hidden_count += delta
                if self.grouped:
                    name = self.folders[i]
                    if i in self.group_stats[name][0]:
                        self.group_stats[name][2] += delta
                        dirty.add(name)
            for name in dirty:
                self._group_header(name)
        self.changed.emit()

    def select_matching(self):
        if self.visible and any(self.filters):
            with QSignalBlocker(self):
                self.select_rows(self.marked - self.visible, False)
                self.select_rows(self.visible, True)
            self.changed.emit()

    def keep_visible(self):
        if self.visible:
            self.select_rows(self.marked - self.visible, False)

    def toggle_all(self):
        self.collapsed = set() if set(self.groups) <= self.collapsed else set(self.groups)
        self.apply_filter(*self.filters)

    def local_file(self, i):
        key, side, *_ = self.item(i, 0).data(DATA)
        old = self.item(i, 1).data(GROUP)
        if key.startswith("外部 | ") and "/" not in key:
            return c.path(c.ROOT, key)
        return c.file_target(old if old and side != c.SIDE else key, False)

    def locate(self, i, j=0):
        if not self.item(i, 0).data(DATA) or self.parentWidget() is None:
            return
        try:
            path = self.local_file(i)
            if path.exists():
                subprocess.Popen(["explorer.exe", "/select,", str(path)])
            elif path.parent.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            else:
                raise ValueError("此文件和所在目录尚未同步到本机。")
        except (ValueError, OSError) as exc:
            QMessageBox.information(self, "文件位置", str(exc))

    def menu(self, pos):
        i = self.rowAt(pos.y())
        if i < 0 or not (data := self.item(i, 0).data(DATA)):
            return
        key, _, _, _ = data
        try:
            path = self.local_file(i)
        except (ValueError, OSError):
            path = None
        menu = QMenu(self)
        as_text = path and path.suffix.lower() in {
            ".py",
            ".bat",
            ".cmd",
            ".ps1",
            ".js",
            ".vbs",
            ".sh",
            ".reg",
            ".tex",
            ".json",
            ".toml",
            ".md",
        }
        launch = menu.addAction("以文本打开本机文件" if as_text else "打开本机文件")
        launch.setEnabled(
            bool(
                path
                and path.is_file()
                and path.suffix.lower()
                not in {
                    ".exe",
                    ".dll",
                    ".com",
                    ".scr",
                    ".msi",
                    ".hta",
                    ".lnk",
                    ".url",
                    ".pif",
                    ".cpl",
                    ".msc",
                    ".jar",
                }
            )
        )
        locate = menu.addAction("打开所在文件夹")
        locate.setEnabled(bool(path and path.parent.is_dir()))
        copy = menu.addAction("复制本机路径" if path else "复制相对路径")
        info = menu.addAction("查看两端文件信息")
        menu.addSeparator()
        only = menu.addAction("仅勾选此项" if data[-1] == 5 else "仅勾选此文件")
        only.setToolTip("只调整文件清单的勾选，Git 和删除项单独确认")
        uncheck = menu.addAction("取消勾选同目录文件")
        selected = menu.exec(self.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if selected == launch:
            if as_text:
                subprocess.Popen(["notepad.exe", str(path)])
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                QMessageBox.information(self, "无法打开", "请检查文件是否存在或已关联应用。")
        elif selected == locate:
            self.locate(i)
        elif selected == copy:
            QApplication.clipboard().setText(str(path) if path else key)
        elif selected == info:
            self.show_info(i, key)
        elif selected == only:
            self.select_only(i)
        elif selected == uncheck:
            self.select_rows(
                [
                    j
                    for j, data in self.entries()
                    if data[0].rpartition("/")[0] == key.rpartition("/")[0]
                ],
                False,
            )

    def select_only(self, index):
        if index not in self.records:
            return
        with QSignalBlocker(self):
            self.select_rows(self.marked - {index}, False)
            self.select_rows((index,), True)
        self.changed.emit()

    def show_info(self, i, key):
        old = self.item(i, 1).data(GROUP)
        lines = []
        for side, label in LABEL.items():
            name = old if old and side != self.item(i, 0).data(DATA)[1] else key
            obj = self.plan["files"][side].get(name)
            details = "无文件记录"
            if obj:
                stamp = datetime.fromtimestamp(obj[2] / 1e9).strftime("%Y-%m-%d %H:%M:%S")
                details = f"{size(obj[1])}   ·   {stamp}\nSHA-256   {obj[0]}"
            lines.append(label + "   " + name + "\n" + details)
        box = QMessageBox(self)
        box.setWindowTitle("两端文件信息")
        box.setTextFormat(Qt.PlainText)
        box.setText("\n\n".join(lines))
        box.exec()
