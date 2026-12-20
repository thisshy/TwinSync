import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

import core as c
from appearance import button, icon, label, recolor_buttons, tone
from route_ui import LinkSettings
from sync import size


class Scopes(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("选择同步目录")
        self.resize(580, 570)
        self.known = {}
        for key in win.known_dirs + win.selection:
            parts = key.split("/")
            for i in range(1, len(parts)):
                self.known.setdefault("/".join(parts[:i]), set()).add("/".join(parts[: i + 1]))
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(12)
        v.addWidget(label("选择同步目录", "h"))
        v.addWidget(
            label("展开普通文件夹可选子目录。勾选父目录包含全部下级，Git 仓库整体同步。", "small")
        )
        self.tree = tree = QTreeWidget()
        tree.setHeaderHidden(True)
        v.addWidget(tree)
        self.items = {}
        self.chosen = set(win.selection)
        self.all = QCheckBox("全部目录（包括今后新增的桌面目录）")
        self.all.setChecked(not self.chosen)
        v.insertWidget(2, self.all)
        self.all.toggled.connect(self.set_all)
        roots = set(win.folders) | {s.split("/")[0] for s in self.chosen}
        for key in sorted(roots, key=str.casefold):
            self.insert(tree, key)
        tree.itemExpanded.connect(self.load)
        for key in win.selection:
            parts = key.split("/")
            for i in range(1, len(parts)):
                parent = self.items.get("/".join(parts[:i]))
                if parent:
                    parent.setExpanded(True)
        tree.itemChanged.connect(self.toggle)
        h = QHBoxLayout()
        v.addLayout(h)
        clear = button("清空")
        clear.clicked.connect(lambda: self.set_all(False))
        h.addWidget(clear)
        h.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        h.addWidget(cancel)
        save = button("确定", "", "primary")
        save.clicked.connect(self.submit)
        h.addWidget(save)

    def insert(self, parent, key):
        node = QTreeWidgetItem(parent)
        node.setData(0, Qt.UserRole, key)
        self.items[key] = node
        title = "桌面散放文件" if key == "." else key.split("/")[-1]
        node.setText(0, " " + title + ("   ·   Git" if key in c.REPOS else ""))
        node.setToolTip(0, key)
        node.setIcon(
            0,
            icon(
                "branch" if key in c.REPOS else "folder", "#" + tone(2 if key in c.REPOS else 0)[0]
            ),
        )
        node.setCheckState(0, Qt.Checked if self.active(key) else Qt.Unchecked)
        if key not in c.REPOS and key != ".":
            node.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

    def active(self, key):
        return self.all.isChecked() or any(key == k or key.startswith(k + "/") for k in self.chosen)

    def load(self, node):
        if node.childCount():
            return
        key = node.data(0, Qt.UserRole)
        try:
            children = set(c.subfolders(key))
        except (ValueError, OSError):
            children = set()
        children.update(self.known.get(key, ()))
        prev = self.tree.blockSignals(True)
        try:
            for k in sorted(children, key=str.casefold):
                self.insert(node, k)
            if not children:
                node.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicator)
        finally:
            self.tree.blockSignals(prev)

    def refresh(self):
        self.tree.blockSignals(True)
        for k, item in self.items.items():
            item.setCheckState(0, Qt.Checked if self.active(k) else Qt.Unchecked)
        self.tree.blockSignals(False)

    def set_all(self, on):
        self.all.blockSignals(True)
        self.all.setChecked(on)
        self.all.blockSignals(False)
        self.chosen.clear()
        self.refresh()

    def toggle(self, item, col):
        key = item.data(0, Qt.UserRole)
        on = item.checkState(0) == Qt.Checked
        if self.all.isChecked():
            self.all.blockSignals(True)
            self.all.setChecked(False)
            self.all.blockSignals(False)
            self.chosen = {k for k in self.items if "/" not in k}
        # Unchecking part of a selected tree splits its parent into siblings.
        parts = key.split("/")
        for i in range(1, len(parts)):
            k = "/".join(parts[:i])
            if k in self.chosen:
                self.chosen.remove(k)
                self.chosen.update(x for x in self.items if x.rpartition("/")[0] == k)
        self.chosen = {k for k in self.chosen if k != key and not k.startswith(key + "/")}
        if on:
            self.chosen.add(key)
        self.refresh()

    def submit(self):
        if not self.all.isChecked() and not self.chosen:
            QMessageBox.information(self, "选择范围", "请至少勾选一个目录。")
            return
        self.accept()


class Settings(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("偏好设置")
        self.resize(560, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)
        layout.addWidget(label("偏好设置", "h"))
        self.links = LinkSettings(win)
        layout.addWidget(self.links)
        self.finished.connect(lambda _: self.links.cancel())
        self.auto = QCheckBox("打开应用时自动扫描差异")
        self.auto.setChecked(win.prefs.get("auto", True))
        self.dark = QCheckBox("深色模式")
        self.dark.setChecked(win.prefs.get("dark", False))
        self.keys = QCheckBox("本次允许提交私有 GitHub 仓库的密钥")
        self.keys.setChecked(win.keys.isChecked())
        for b in (self.auto, self.dark, self.keys):
            layout.addWidget(b)
        tip = label(
            "密钥选项仅对本次运行有效。勾选后 .env、.key 和 .pem 文件可能写入 Git 历史，提交前会列出文件名。",
            "small",
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)
        if c.CONFIG.get("allow_private_keys") is not True:
            self.keys.setChecked(False)
            self.keys.hide()
            tip.hide()
        h = QHBoxLayout()
        layout.addLayout(h)
        h.addStretch()
        for name, style, fn in [("取消", "", self.reject), ("保存", "primary", self.accept)]:
            b = button(name, "", style)
            b.clicked.connect(fn)
            h.addWidget(b)


class Backups(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("本机备份")
        self.resize(850, 530)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(12)
        v.addWidget(label("旧版文件备份   ·   保留 15 天", "h"))
        v.addWidget(
            label(
                "仅列出旧版留下的备份，到期自动删除。恢复将直接覆盖本机同名文件。",
                "small",
            )
        )
        search = QLineEdit()
        search.setPlaceholderText("搜索路径或文件名")
        search.setClearButtonEnabled(True)
        v.addWidget(search)
        tree = self.tree = QTreeWidget()
        tree.setRootIsDecorated(False)
        tree.setHeaderLabels(["备份时间", "大小", "文件路径"])
        tree.setColumnWidth(0, 180)
        tree.setColumnWidth(1, 100)
        tree.setSelectionMode(QAbstractItemView.SingleSelection)
        v.addWidget(tree)
        self.restore = button("恢复选中版本", "history", "primary")
        self.restore.setEnabled(False)
        self.restore.clicked.connect(self.recover)
        tree.itemSelectionChanged.connect(self.check)
        search.textChanged.connect(self.filter)
        h = QHBoxLayout()
        v.addLayout(h)
        self.count = label("", "sub")
        h.addWidget(self.count)
        h.addStretch()
        close = button("关闭")
        close.clicked.connect(self.reject)
        h.addWidget(close)
        h.addWidget(self.restore)
        self.updated = False
        for folder, k, n in c.backup_items():
            dt = time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(c.backup_created_ns(folder) / 1e9)
            )
            item = QTreeWidgetItem(tree, [dt, size(n), k])
            item.setToolTip(2, k)
            item.setData(0, Qt.UserRole, (folder, k))
        self.filter("")
        recolor_buttons(self)

    def check(self):
        self.restore.setEnabled(any(not i.isHidden() for i in self.tree.selectedItems()))

    def filter(self, text):
        count = 0
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            it.setHidden(text.casefold() not in it.text(2).casefold())
            count += not it.isHidden()
        self.count.setText(f"共 {count} 份备份" if count else "没有匹配的本机备份")
        self.check()

    def recover(self):
        item = self.tree.currentItem()
        if not item or item.isHidden():
            return
        folder, key = item.data(0, Qt.UserRole)
        try:
            expected = c.recovery_plan(folder, key)
            msg = (
                "直接覆盖本机当前文件，无法撤销。确认恢复" if expected[1] else "恢复本机缺失的文件"
            )
            if (
                QMessageBox.question(
                    self,
                    "恢复本机备份",
                    f"{msg}？\n\n{key}\n备份时间  {item.text(0)}",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
            c.recover(folder, key, expected)
            self.updated = True
            self.accept()
        except Exception as e:
            QMessageBox.warning(self, "无法恢复", str(e))
