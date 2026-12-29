"""Read-only Git and log views, and a review of the current file selection."""

from PySide6.QtCore import QSignalBlocker, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QListView,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from appearance import button, label, recolor_buttons
from folder_roots import display
from sync import LABEL, size


def search_field(hint):
    edit = QLineEdit()
    edit.setPlaceholderText(hint)
    edit.setAccessibleName(hint)
    edit.setClearButtonEnabled(True)
    return edit


class FileReview(QDialog):
    """Edits stay local to the dialog until the user accepts them."""

    def __init__(self, parent, files):
        super().__init__(parent)
        self.setWindowTitle("核对已选文件与目录")
        self.resize(810, 510)
        self.setMinimumSize(580, 365)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(label("已选文件与目录", "h"))
        layout.addWidget(label("取消勾选可移出本次清单。Git 和永久删除单独核对。", "sub"))
        self.search = search_field("搜索文件名、目录、设备或操作")
        layout.addWidget(self.search)
        self.model = QStandardItemModel(self)
        self.source_rows = []
        self.view = QListView()
        self.view.setAccessibleName("已选文件清单，原页面隐藏的项目排在前面")
        self.view.setUniformItemSizes(True)
        self.view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.view.setTextElideMode(Qt.ElideMiddle)
        for i in sorted(files.marked, key=lambda i: (i in files.visible, i)):
            key, side, amount, _, op, old, _ = files.records[i]
            name = display(old) + " → " + display(key) if old else display(key)
            tag = "当前隐藏" if i not in files.visible else "当前可见"
            text = f"{tag}   ·   {LABEL[side]}发出   ·   {op}   ·   {name}"
            item = QStandardItem(text)
            item.setCheckable(True)
            item.setCheckState(Qt.Checked)
            item.setToolTip(text + ("\n" + size(amount) if amount else ""))
            self.model.appendRow(item)
            self.source_rows.append(i)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        self.view.setModel(self.proxy)
        layout.addWidget(self.view, 1)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.summary = label("", "strong")
        foot.addWidget(self.summary, 1)
        self.excluded = set()
        self.model.itemChanged.connect(self.update_selection)
        self.update_selection()
        close = button("取消")
        close.clicked.connect(self.reject)
        close.setDefault(True)
        foot.addWidget(close)
        apply = button("更新勾选", "", "primary")
        apply.setAutoDefault(False)
        apply.clicked.connect(self.accept)
        foot.addWidget(apply)
        self.search.setFocus()
        recolor_buttons(self)

    def update_selection(self, item=None):
        if item is not None:
            i = self.source_rows[item.row()]
            if item.checkState() == Qt.Checked:
                self.excluded.discard(i)
            else:
                self.excluded.add(i)
        count = len(self.excluded)
        self.summary.setText(
            f"保留勾选 {len(self.source_rows) - count:,} 项   ·   移出 {count:,} 项"
        )


def repo_changes(name, pair):
    lines = []
    for side, part in pair.items():

        def add(action, path, side=side):
            lines.append(f"{LABEL[side]} · {action} · {name}/{path}")

        added = set(part.get("added", ()))
        for path, sha in part.get("changes", {}).items():
            add("删除" if sha == "deleted" else "新增" if path in added else "修改", path)
        if part.get("rules"):
            add("更新规则", ".gitignore")
        for path in part.get("keys", {}):
            add("经确认后提交敏感文件", path)
        protected = set(part.get("secrets", ())) - set(part.get("keys", ()))
        if protected:
            lines.append(f"{LABEL[side]} · 已排除 {len(protected)} 个受保护文件 · {name}")
        if part.get("missing"):
            lines.append(f"{LABEL[side]} · 将克隆仓库 · {name}")
        elif part.get("error") or part.get("err"):
            lines.append(f"{LABEL[side]} · 需处理 · {name} · {part.get('error') or part['err']}")
    return lines


class RepositoryPane(QWidget):
    def __init__(self, table, show_log):
        super().__init__()
        self.table = table
        self.table.setAccessibleName("Git 仓库，选中后在下方显示文件明细")
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.lines = {}
        self.table.currentCellChanged.connect(self.describe)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        splitter = QSplitter(Qt.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(table)
        body = QWidget()
        lower = QVBoxLayout(body)
        lower.setContentsMargins(2, 4, 2, 0)
        lower.setSpacing(4)
        head = QHBoxLayout()
        self.caption = label("仓库详情", "strong")
        self.caption.setMinimumWidth(1)
        head.addWidget(self.caption, 1)
        self.link = button("查看相关记录", "next", "link")
        self.link.clicked.connect(lambda: show_log(self.current_repo()))
        head.addWidget(self.link)
        lower.addLayout(head)
        self.detail = QPlainTextEdit()
        self.detail.setAccessibleName("选中仓库的变更和排除项")
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(56)
        lower.addWidget(self.detail, 1)
        splitter.addWidget(body)
        splitter.setSizes([230, 170])
        layout.addWidget(splitter)
        self.shortcut = QShortcut(QKeySequence(Qt.Key_Return), table)
        self.shortcut.setContext(Qt.WidgetShortcut)
        self.shortcut.activated.connect(self.detail.setFocus)
        self.describe()

    def current_repo(self):
        item = self.table.item(self.table.currentRow(), 1)
        return item.text().strip() if item else ""

    def describe(self, *_):
        repo = self.current_repo()
        self.caption.setText("仓库详情" + ("   ·   " + repo if repo else ""))
        self.link.setEnabled(bool(repo and self.lines.get(repo)))
        self.detail.setPlainText("\n".join(self.lines.get(repo, ())))
        self.detail.setPlaceholderText(
            "当前没有需要提交的文件，请核对上方版本。" if repo else "选择一个仓库查看变更明细。"
        )


class RecordPane(QWidget):
    def __init__(self):
        super().__init__()
        self.source = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        top = QHBoxLayout()
        self.search = search_field("搜索仓库、路径、操作或错误")
        top.addWidget(self.search, 1)
        self.problem = button("只看异常")
        self.problem.setCheckable(True)
        self.problem.toggled.connect(self.render)
        top.addWidget(self.problem)
        self.count = label("", "small")
        top.addWidget(self.count)
        layout.addLayout(top)
        self.view = QPlainTextEdit()
        self.view.setAccessibleName("本次操作和复查记录")
        self.view.setReadOnly(True)
        layout.addWidget(self.view, 1)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.render)
        self.search.textChanged.connect(lambda: self.delay.start(110))
        self.load("")

    def load(self, text, term=""):
        self.source = text
        with QSignalBlocker(self.search), QSignalBlocker(self.problem):
            self.search.setText(term)
            self.problem.setChecked(False)
        self.render()

    def render(self):
        self.delay.stop()
        term = self.search.text().strip().casefold()
        problems = self.problem.isChecked()
        words = (
            "失败",
            "未完成",
            "暂停",
            "错误",
            "需处理",
            "无法",
            "离线",
            "跳过",
            "中断",
            "不可用",
        )
        matches = [
            line
            for line in self.source.splitlines()
            if term in line.casefold() and (not problems or any(x in line for x in words))
        ]
        self.view.setPlainText("\n".join(matches))
        self.view.setPlaceholderText(
            "没有匹配的记录" if term or problems else "扫描提示、提交清单和执行结果将在这里显示。"
        )
        self.count.setText(f"{len(matches):,} 行" if self.source else "")


def count_plan(plan):
    return sum(len(plan.get(k, ())) for k in ("ops", "dirs", "moves", "removals", "git"))


def action_counts(log):
    """Count top-level operations only, excluding Git substeps and saved copies."""
    from collections import Counter

    if log is None:
        return {}
    return Counter(
        (kind, status)
        for kind, _, _, status in log.items
        if kind not in ("Git 提交", "Git 规则", "Git 删除", "保存副本")
    )


def report_text(counts, result, failed):
    if not counts:
        return (result[-1] if result else "操作结束") + ("   ·   有未完成项" if failed else "")
    ok = [(kind, n) for (kind, state), n in counts.items() if state == "成功"]
    total = sum(n for _, n in ok)
    incomplete = sum(n for (_, state), n in counts.items() if state in ("失败", "跳过"))
    if failed or incomplete:
        rest = f"{incomplete:,} 项未完成" if incomplete else "存在未完成项"
        return f"{total:,} 项成功   ·   {rest}"
    if len(ok) == 1 and ok[0][0] == "文件复制":
        return f"已传输 {total:,} 个文件"
    return f"已完成 {total:,} 项" if total else "核对完成"
