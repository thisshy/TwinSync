"""Local snapshot management, independent of both the peer and the sync plan."""

import time

from PySide6.QtCore import Qt, QThread
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

import core as c
import cx_backup as backups
from appearance import EmptyState, button, label, mark, panel, recolor_buttons, set_details
from cx_store import Store
from motion import FlowBar
from sync import size


class Work(QThread):
    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn
        self.error = ""
        self.result = None

    def run(self):
        try:
            self.result = self.fn()
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


class CodexBackups(QDialog):
    def __init__(self, parent, store=None):
        super().__init__(parent)
        self.store = store or Store()
        self.work = None
        self.entries = []
        self.setWindowTitle("TwinSync  ·  Codex 备份")
        self.resize(900, 590)
        self.setMinimumSize(780, 490)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(12)
        header = QHBoxLayout()
        v.addLayout(header)
        header.addWidget(mark("backup", 2, 40, 23))
        title = QVBoxLayout()
        header.addLayout(title, 1)
        title.addWidget(label("旧版 Codex 备份", "h"))
        self.total = label("", "small")
        title.addWidget(self.total)
        self.refresh = button("刷新", "scan")
        self.refresh.clicked.connect(lambda: self.reload())
        header.addWidget(self.refresh)
        opts, row = panel("toolbar", 14, 10, False)
        v.addWidget(opts)
        row.addWidget(label(f"保留 {c.CODEX_BACKUP_DAYS} 天（两周）", "strong"))
        hint = label("仅显示旧版留下的备份，过期自动永久删除。", "small")
        hint.setWordWrap(True)
        row.addWidget(hint, 1)
        t = self.table = QTableWidget(0, 4)
        self.empty = EmptyState(t, "本机没有旧版 Codex 备份", "backup")
        t.setHorizontalHeaderLabels(["备份时间", "来源", "可恢复内容", "大小"])
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.setShowGrid(False)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(40)
        t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        t.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        t.setColumnWidth(0, 186)
        t.setColumnWidth(1, 90)
        t.setColumnWidth(3, 108)
        t.itemSelectionChanged.connect(self.enable)
        v.addWidget(t, 1)
        self.progress = FlowBar()
        self.progress.setFixedHeight(4)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        v.addWidget(self.progress)
        self.status = label("", "sub")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        bottom = QHBoxLayout()
        v.addLayout(bottom)
        tip = label("请先退出本机 Codex。只还原被覆盖的内容，保留同步新增项及其他聊天。", "small")
        tip.setWordWrap(True)
        bottom.addWidget(tip, 1)
        self.cancel = button("关闭")
        self.cancel.clicked.connect(self.reject)
        bottom.addWidget(self.cancel)
        self.go = button("预览恢复", "history", "primary")
        self.go.clicked.connect(self.preview)
        bottom.addWidget(self.go)
        self.controls = [t, self.refresh, self.cancel]
        recolor_buttons(self)
        self.reload()

    def enable(self):
        i = self.table.currentRow()
        self.go.setEnabled(self.work is None and 0 <= i < len(self.entries) and self.entries[i][-1])

    def show_status(self, text):
        self.status.setText(text[:320])
        self.status.setToolTip(text)

    def run(self, note, fn, then):
        if self.work:
            return
        self.show_status(note)
        self.progress.show()
        for w in self.controls + [self.go]:
            w.setEnabled(False)
        self.callback = then
        self.work = Work(fn, self)
        self.work.finished.connect(self.complete)
        self.work.start()

    def complete(self):
        task = self.work
        task.wait()
        self.work = None
        task.deleteLater()
        self.progress.hide()
        for w in self.controls:
            w.setEnabled(True)
        self.enable()
        if task.error:
            self.show_status(task.error)
        else:
            self.callback(task.result)

    def reload(self, note=""):
        def done(result):
            self.entries, issues = result
            self.render()
            self.show_status(
                note + " ".join(issues)
                if note or issues
                else "选择一个批次查看恢复范围。恢复之前会另存本机当前版本。"
            )

        self.run("正在检查本机备份…", lambda: backups.inventory(self.store.state), done)

    def render(self):
        total = size(sum(e[2] for e in self.entries))
        self.total.setText(f"共 {len(self.entries)} 批备份   ·   占用 {total}")
        t = self.table
        t.setRowCount(0)
        t.setRowCount(len(self.entries))
        self.empty.setVisible(not self.entries)
        for i, (kind, name, n, tag, contents, ok) in enumerate(self.entries):
            stamp = time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(c.backup_created_ns(name) / 1e9)
            )
            for j, val in enumerate((stamp, tag, contents, size(n))):
                item = QTableWidgetItem(val)
                item.setToolTip(contents + "\n" + str(self.store.state / kind / name))
                t.setItem(i, j, item)
        self.enable()

    def preview(self):
        kind, name, *_ = self.entries[self.table.currentRow()]
        self.run(
            "正在核对备份、账号和本机变化…",
            lambda: backups.preview(self.store, kind, name),
            self.confirm,
        )

    def confirm(self, plan):
        skip = plan["skip"]
        if not plan["details"]:
            self.show_status("没有可恢复的差异。" + "、".join(skip))
            return
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setTextFormat(Qt.PlainText)
        msg.setWindowTitle("确认恢复本机 Codex")
        msg.setText("恢复此批次的原件？")
        body = backups.summary(plan)
        if skip:
            body += f"\n已跳过 {len(skip)} 个有后续变化或不可恢复的项目。"
        if plan["legacy"]:
            body += "\n旧版备份无法判断同步后是否编辑过。恢复将覆盖所列项目的新进展。"
        if plan["memory"]:
            body += "\n完整记忆将替换两版记忆目录、笔记和数据库。"
        body += "\n恢复将直接覆盖当前版本，无法撤销。请保持本机 Codex 关闭。"
        msg.setInformativeText(body)
        set_details(
            msg, plan["name"] + "\n" + "\n".join(plan["details"] + ["跳过 · " + k for k in skip])
        )
        yes = msg.addButton("确认恢复", QMessageBox.AcceptRole)
        msg.setDefaultButton(msg.addButton("取消", QMessageBox.RejectRole))
        msg.exec()
        if msg.clickedButton() != yes:
            self.show_status("已取消恢复。")
            return
        self.run(
            "正在恢复本机数据…",
            lambda: backups.restore(self.store, plan),
            lambda _: self.reload(note="恢复完成。"),
        )

    def reject(self):
        if not self.work:
            super().reject()

    def closeEvent(self, event):
        if self.work:
            event.ignore()
        else:
            event.accept()
