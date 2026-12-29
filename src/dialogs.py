import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import core as c
from appearance import EmptyState, button, label, panel, recolor_buttons, section
from folder_ui import Scopes as Scopes
from route_ui import LinkSettings
from sync import size


class Settings(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("偏好设置")
        self.resize(620, 584)
        self.setMinimumSize(500, 350)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        layout.addLayout(section("偏好设置", "settings"))
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        cards = QVBoxLayout(content)
        cards.setContentsMargins(0, 0, 4, 0)
        cards.setSpacing(10)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        network, area = panel(pad=14, gap=10)
        cards.addWidget(network)
        self.links = LinkSettings(win)
        area.addWidget(self.links)
        self.finished.connect(lambda _: self.links.cancel())
        choices, form = panel(pad=16, gap=11)
        cards.addWidget(choices)
        form.addWidget(label("启动与外观", "strong"))
        self.auto = QCheckBox("打开应用时自动扫描差异")
        self.auto.setChecked(win.prefs.get("auto", True))
        self.dark = QCheckBox("深色模式")
        self.dark.setChecked(win.prefs.get("dark", False))
        self.reduce = QCheckBox("减少动效")
        self.reduce.setChecked(win.prefs.get("reduce_motion", False))
        self.reduce.setToolTip("关闭回弹、转场、粒子和持续动画，保留进度与状态提示")
        form.addWidget(self.auto)
        visual = QHBoxLayout()
        form.addLayout(visual)
        visual.addWidget(self.dark)
        visual.addWidget(self.reduce)
        visual.addStretch()
        git, options = panel(pad=12)
        cards.addWidget(git)
        heading = QHBoxLayout()
        options.addLayout(heading)
        heading.addWidget(label("本次 Git 提交", "strong"))
        self.permission = label("", "small")
        heading.addWidget(self.permission)
        heading.addStretch()
        self.advanced = button("展开高级选项", "", "link")
        self.advanced.setAutoDefault(False)
        self.advanced.setCheckable(True)
        heading.addWidget(self.advanced)
        self.keys = QCheckBox("允许提交私有 GitHub 仓库的密钥（仅本次运行有效）")
        self.keys.setChecked(win.keys.isChecked())
        options.addWidget(self.keys)
        tip = label(
            "勾选后 .env、.key 和 .pem 文件可能写入 Git 历史。提交前会列出文件名，仍可跳过。",
            "small",
        )
        tip.setWordWrap(True)
        options.addWidget(tip)
        self.keys.hide()
        tip.hide()

        def expand(opened):
            self.advanced.setText("收起高级选项" if opened else "展开高级选项")
            self.keys.setVisible(opened)
            tip.setVisible(opened)
            if opened:
                self.keys.setFocus()
                QTimer.singleShot(0, self, lambda: scroll.ensureWidgetVisible(tip))

        def update_permission(checked):
            self.permission.setText("本次已允许提交密钥" if checked else "密钥默认跳过")

        self.advanced.toggled.connect(expand)
        self.keys.toggled.connect(update_permission)
        update_permission(self.keys.isChecked())
        if c.CONFIG.get("allow_private_keys") is not True:
            self.keys.setChecked(False)
            git.hide()
        cards.addStretch()
        h = QHBoxLayout()
        layout.addLayout(h)
        h.addStretch()
        for name, style, fn in [("取消", "", self.reject), ("保存", "primary", self.accept)]:
            b = button(name, "", style)
            b.clicked.connect(fn)
            h.addWidget(b)
        recolor_buttons(self)


class Backups(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("本机备份")
        self.resize(850, 530)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(12)
        v.addLayout(section("旧版文件备份   ·   保留 15 天", "backup", 2))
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
        self.empty = EmptyState(tree, "暂无匹配的旧版文件备份", "backup")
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
        self.empty.setVisible(not count)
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
