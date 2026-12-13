import sys
import time
import traceback

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import core as c
from single_window import acquire
from sync import LABEL, Session, copy_name, latest_source, size
from worker import VERSION

WINDOW_TITLE = f"TwinSync {VERSION}  ·  桌面同步"
ACTIONS = {
    "skip": "暂时跳过",
    "latest": "以修改时间最新的为准",
    "desktop": "以台式机为准",
    "laptop": "以笔记本为准",
    "both": "保留两份",
}
CSS = """
QWidget{background:#f5f7fa;color:#182b3c;font:10pt 'Microsoft YaHei UI'}
QLabel#title{font:700 20pt 'Segoe UI';color:#102d3a}
QLabel#sub{color:#546b7a;font-size:10pt}
QLabel#badge{background:#def2ec;color:#076251;border-radius:12px;padding:6px 14px;font-weight:600}
QPushButton,QComboBox{border:1px solid #cbd7de;background:white;border-radius:6px;padding:7px 15px}
QPushButton:hover{border-color:#168875;background:#edf8f5}
QPushButton#go{background:#007b68;border:1px solid #007b68;color:white;font-weight:600}
QPushButton#go:hover{background:#006759}
QPushButton:disabled,QPushButton#go:disabled{background:#e7ecf1;color:#8b9ca9;border-color:#e7ecf1}
QTabWidget::pane{border:1px solid #dce4e9;background:white}
QTabBar::tab{padding:10px 17px;color:#627688;border-bottom:3px solid transparent}
QTabBar::tab:selected{color:#007763;border-color:#007763;font-weight:600}
QTableWidget,QPlainTextEdit,QListWidget{background:white;alternate-background-color:#f9fbfc;border:none;selection-background-color:#d8f4ed;selection-color:#003e36}
QHeaderView::section{background:#ecf1f5;color:#445b6e;border:none;padding:8px;text-align:left}
QProgressBar{border:none;background:#e1e8ed}QProgressBar::chunk{background:#008874}
"""


class Task(QThread):
    status = Signal(str)
    result = Signal(object)
    applied = Signal(object)

    def __init__(self, job, refresh=None):
        super().__init__()
        self.job = job
        self.refresh = refresh

    def run(self):
        try:
            with Session(self.status.emit) as s:
                if self.refresh is None:
                    out = self.job(s)
                else:
                    # Keep both locks until the new snapshot has been read. A partial
                    # operation may also change the trees, so refresh it just once.
                    try:
                        report = self.job(s)
                    except Exception as e:
                        c.history(traceback.format_exc())
                        report = (["操作中断"], [str(e)])
                    self.applied.emit(report)
                    out = s.scan(*self.refresh)
            self.result.emit((True, out))
        except Exception as e:
            self.result.emit((False, str(e)))
            c.history(traceback.format_exc())


def table(headers, index):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(38)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(index, QHeaderView.Stretch)
    return t


def row(t, *values):
    i = t.rowCount()
    t.insertRow(i)
    for j, v in enumerate(values):
        it = QTableWidgetItem("  " + str(v) + "  ")
        it.setToolTip(str(v))
        t.setItem(i, j, it)
        if j == 0:
            it.setForeground(
                QColor("#006c59" if v not in ("冲突", "已跳过", "需处理") else "#ae4c14")
            )


def git_label(info):
    if not info:
        return "离线"
    if info.get("missing"):
        return "将克隆"
    if info.get("error"):
        return "需处理"
    count = len(info["changes"]) + len(info.get("keys", {}))
    return info["head"][:7] + (f" · {count} 处修改" if count else "")


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(1140, 730)
        self.setMinimumSize(900, 560)
        w = QWidget()
        self.setCentralWidget(w)
        v = QVBoxLayout(w)
        v.setContentsMargins(26, 20, 26, 22)
        v.setSpacing(14)
        h = QHBoxLayout()
        v.addLayout(h)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(40, 40))
        h.addWidget(logo)
        title = QLabel("TwinSync")
        title.setObjectName("title")
        h.addWidget(title)
        h.addSpacing(16)
        h.addWidget(QLabel("台式机    ⇄    笔记本"))
        h.addStretch()
        self.badge = QLabel("本机 · " + LABEL[c.SIDE])
        self.badge.setObjectName("badge")
        h.addWidget(self.badge)
        self.summary = QLabel("先扫描差异，确认后再同步。两端都改过的文件会保留原样。")
        self.summary.setWordWrap(True)
        v.addWidget(self.summary)
        h = QHBoxLayout()
        v.addLayout(h)
        self.mode = QComboBox()
        self.mode.addItems(["全部同步", "仅 Git 仓库", "仅本地文件"])
        h.addWidget(self.mode)
        self.scope = QPushButton("全部目录")
        h.addWidget(self.scope)
        self.keys = QCheckBox("包含私有库密钥")
        h.addWidget(self.keys)
        self.keys.setVisible(c.CONFIG.get("allow_private_keys") is True)
        self.keys.setToolTip("仅限已验证的私有 GitHub 仓库，提交前逐项列出 .env、.key 和 .pem")
        h.addStretch()
        self.log = QPushButton("同步历史")
        h.addWidget(self.log)
        self.scan = QPushButton("扫描差异")
        h.addWidget(self.scan)
        self.go = QPushButton("一键同步")
        self.go.setObjectName("go")
        h.addWidget(self.go)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)
        self.repos = table(["状态", "仓库", "台式机", "笔记本", "远端 main"], 1)
        self.files = table(["发送方向", "文件路径", "大小", "操作"], 1)
        self.conf = table(
            ["状态", "文件路径", "台式机 · 修改时间", "笔记本 · 修改时间", "处理方式"], 1
        )
        self.conf.setTextElideMode(Qt.ElideLeft)
        self.conf.verticalHeader().setDefaultSectionSize(53)
        self.conf.horizontalHeader().setSectionResizeMode(4, QHeaderView.Fixed)
        self.conf.setColumnWidth(4, 194)
        self.confPane = QWidget()
        layout = QVBoxLayout(self.confPane)
        layout.setContentsMargins(6, 8, 6, 6)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        tools.addWidget(QLabel("批量设置选中行"))
        self.batch = QComboBox()
        self.batch.setMinimumWidth(196)
        for key, name in ACTIONS.items():
            self.batch.addItem(name, key)
        tools.addWidget(self.batch)
        assign = QPushButton("应用到选中行")
        assign.clicked.connect(self.assign)
        tools.addWidget(assign)
        tools.addStretch()
        self.fix = QPushButton("只处理冲突")
        self.fix.setObjectName("go")
        self.fix.clicked.connect(self.resolve)
        tools.addWidget(self.fix)
        layout.addWidget(self.conf)
        tip = QLabel(
            "点击文件路径后按 Ctrl+A 全选。按最新时间处理时，箭头指向被覆盖的一端，时间相同则跳过。"
        )
        tip.setObjectName("sub")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        self.info = QPlainTextEdit()
        self.info.setReadOnly(True)
        for tab, t in zip(
            (self.repos, self.files, self.confPane, self.info),
            ("仓库", "文件", "冲突与删除", "详细记录"),
        ):
            self.tabs.addTab(tab, t)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(3)
        v.addWidget(self.bar)
        self.status = QLabel()
        self.status.setObjectName("sub")
        v.addWidget(self.status)
        self.selection = []
        self.folders = c.folders()
        self.task = None
        self.busy = False
        self.mode.currentIndexChanged.connect(self.reset)
        self.keys.toggled.connect(self.reset)
        self.scope.clicked.connect(self.choose)
        self.scan.clicked.connect(self.preview)
        self.go.clicked.connect(self.apply)
        self.log.clicked.connect(self.logs)
        self.reset()

    def reset(self):
        self.plan = None
        self.go.setEnabled(False)
        self.picks = {}
        self.fix.setEnabled(False)
        for t in (self.repos, self.files, self.conf):
            t.setRowCount(0)
        for r in c.REPOS:
            if not self.selection or r in self.selection:
                row(self.repos, "待扫描", r, "—", "—", c.REPOS[r].split("/")[0])
        self.info.clear()
        for i, name in enumerate(["仓库", "文件", "冲突与删除", "详细记录"]):
            self.tabs.setTabText(i, name)
        self.status.setText("仅手动运行   ·   " + str(c.ROOT))
        self.summary.setText("点击「扫描差异」查看待处理项目。扫描不会提交、推送或覆盖桌面文件。")

    def logs(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("本机同步历史")
        dlg.resize(770, 480)
        box = QVBoxLayout(dlg)
        text = QPlainTextEdit()
        box.addWidget(text)
        text.setReadOnly(True)
        text.setPlainText(c.history() or "暂无记录")
        text.verticalScrollBar().setValue(text.verticalScrollBar().maximum())
        dlg.exec()

    def choose(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("选择桌面目录")
        dlg.resize(420, 490)
        v = QVBoxLayout(dlg)
        lst = QListWidget()
        v.addWidget(lst)
        for f in self.folders:
            it = QListWidgetItem(f if f != "." else "桌面根目录散放的文件")
            it.setData(Qt.UserRole, f)
            it.setCheckState(
                Qt.Checked if not self.selection or f in self.selection else Qt.Unchecked
            )
            lst.addItem(it)
        h = QHBoxLayout()
        v.addLayout(h)
        for label, state in [("全选", Qt.Checked), ("清空", Qt.Unchecked)]:
            b = QPushButton(label)
            b.clicked.connect(
                lambda checked=False, s=state: [
                    lst.item(i).setCheckState(s) for i in range(lst.count())
                ]
            )
            h.addWidget(b)
        btn = QPushButton("确定")
        btn.clicked.connect(dlg.accept)
        h.addWidget(btn)
        if dlg.exec():
            picks = [
                lst.item(i).data(Qt.UserRole)
                for i in range(lst.count())
                if lst.item(i).checkState() == Qt.Checked
            ]
            if not picks:
                return
            self.selection = picks if len(picks) < lst.count() else []
            self.scope.setText(f"已选 {len(picks)} 个目录" if self.selection else "全部目录")
            self.reset()

    def start(self, job, callback, refresh=None):
        self.report = None
        self.confPane.setEnabled(False)
        self.busy = True
        self.bar.setRange(0, 0)
        self.go.setEnabled(False)
        for b in (self.keys, self.mode, self.scan, self.scope):
            b.setEnabled(False)
        self.task = Task(job, refresh)
        self.task.status.connect(self.show_progress)
        self.task.applied.connect(self.action_result)
        self.callback = callback
        self.task.result.connect(self.done)
        self.task.start()

    def show_progress(self, msg):
        self.status.setText(("自动刷新 · " if self.report is not None else "") + msg[:100])

    def action_result(self, report):
        self.report = report
        result, failed = report
        self.reset()
        self.tabs.setCurrentIndex(3)
        self.summary.setText(result[-1] + "   ·   正在刷新当前差异…")
        self.info.setPlainText("\n".join(result + ["未完成 · " + x for x in failed]))
        self.status.setText("正在核对两端最新状态…")

    def done(self, result):
        self.task.wait()
        self.busy = False
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        for b in (self.keys, self.mode, self.scan, self.scope):
            b.setEnabled(True)
        if not result[0]:
            if self.report is not None:
                self.summary.setText(self.report[0][-1] + "   ·   当前差异尚未确认")
                self.info.appendPlainText("\n自动刷新失败 · " + result[1])
                self.status.setText("自动刷新失败，请点击「扫描差异」重试。")
            else:
                self.reset()
                self.status.setText("操作未完成，请重新扫描")
                QMessageBox.warning(self, "操作未完成", result[1])
            return
        self.callback(result[1])

    def preview(self):
        args = (
            ["all", "git", "files"][self.mode.currentIndex()],
            self.selection,
            self.keys.isChecked(),
        )
        self.start(lambda session: session.scan(*args), self.display)

    def display(self, p):
        self.plan = p
        self.folders = p["folders"]
        self.picks = {}
        self.confPane.setEnabled(True)
        for t in (self.repos, self.files, self.conf):
            t.setRowCount(0)
        self.badge.setText("两台在线" if p["online"] else "仅本机 · " + LABEL[c.SIDE])
        lines = list(p["errors"])
        self.keynames = []
        lines.extend("已核对链接目录 · " + k for k in p.get("linked", []))
        lines.extend("两端跳过受保护路径 · " + k for k in p.get("blocked", []))
        if p.get("line_only"):
            lines.append(f"仅换行符不同的 {len(p['line_only'])} 个文件按相同处理，原件未改动。")
        for r, pair in p["git"].items():
            hub = pair.get("desktop", pair.get("laptop"))
            ref = hub.get("ref") or ""
            tag = "已对齐"
            for s, x in pair.items():
                for key, sha in x.get("changes", {}).items():
                    lines.append(
                        f"{LABEL[s]} · {'删除' if sha == 'deleted' else '提交'} · {r}/{key}"
                    )
                for key in x.get("keys", {}):
                    self.keynames.append(f"{LABEL[s]} · {r}/{key}")
                if x.get("rules"):
                    lines.append(f"{LABEL[s]} · 更新 {r}/.gitignore")
                if x.get("secrets"):
                    lines.append(f"{r} · 发现受保护文件，默认不提交")
            if any(x.get("err") or x.get("error") for x in pair.values()):
                tag = "需处理"
            elif any(x.get("missing") for x in pair.values()):
                tag = "将克隆"
            elif any(x.get("changes") or x.get("keys") for x in pair.values()):
                tag = "提交并同步"
            elif any(x.get("head") != ref for x in pair.values()):
                tag = "对齐版本"
            elif any(x.get("rules") for x in pair.values()):
                tag = "配置规则"
            row(
                self.repos,
                tag,
                r,
                git_label(pair.get("desktop")),
                git_label(pair.get("laptop")),
                ref[:7] or "—",
            )
        total = 0
        for k, s in p["ops"]:
            dst = "laptop" if s == "desktop" else "desktop"
            n = p["files"][s][k][1]
            total += n
            row(
                self.files,
                LABEL[s] + " → " + LABEL[dst],
                k,
                size(n),
                "备份后更新" if k in p["files"][dst] else "新增",
            )
        for k, d in p["dirs"]:
            row(self.files, "补到" + LABEL[d], k + "/", "—", "新建目录")
        for tag, files in [("冲突", p["conf"]), ("单边删除", p["deleted"])]:
            for k in files:

                def desc(s):
                    info = p["files"][s].get(k)
                    if not info:
                        return "缺失"
                    stamp = time.strftime(
                        "%Y-%m-%d %H:%M:%S", time.localtime(info[2] // 1000000000)
                    )
                    return stamp + "\n  " + size(info[1]) + " · " + info[0][:7]

                row(self.conf, tag, k, desc("desktop"), desc("laptop"), "跳过")
                if tag == "冲突":
                    pick = QComboBox()
                    index = self.conf.rowCount() - 1
                    for col, side in enumerate(("desktop", "laptop"), 2):
                        meta = p["files"][side].get(k)
                        if meta:
                            stamp = time.strftime(
                                "%Y-%m-%d %H:%M:%S", time.localtime(meta[2] // 1000000000)
                            )
                            self.conf.item(index, col).setToolTip(
                                f"{stamp}.{meta[2] % 1000000000:09d}"
                            )
                    for act, name in ACTIONS.items():
                        if act in LABEL and k not in p["files"][act]:
                            continue
                        if act in ("both", "latest") and any(
                            k not in d for d in p["files"].values()
                        ):
                            continue
                        pick.addItem(name, act)
                    self.picks[k] = pick
                    self.conf.setCellWidget(self.conf.rowCount() - 1, 4, pick)
                    pick.currentIndexChanged.connect(
                        lambda _, key=k, i=index: self.choice_changed(key, i)
                    )
        self.count_choices()
        self.info.setPlainText("\n".join(lines + self.keynames) or "没有待处理的 Git 修改。")
        for i, (title, n) in enumerate(
            [
                ("仓库", len(p["git"])),
                ("文件", self.files.rowCount()),
                ("冲突与删除", self.conf.rowCount()),
            ]
        ):
            self.tabs.setTabText(i, f"{title}  {n}")
        self.summary.setText(
            f"待传输 {len(p['ops'])} 个文件，合计 {size(total)}    ·    内容相同 {len(p['equal'])} 个    ·    冲突 {len(p['conf'])} 个    ·    单边删除 {len(p['deleted'])} 个"
        )
        self.status.setText(
            f"扫描完成   ·   {len(p['errors'])} 条提示，见详细记录   ·   尚未执行同步"
        )
        needs_git = any(
            self.repos.item(i, 0).text().strip() != "已对齐" for i in range(self.repos.rowCount())
        )
        self.tabs.setCurrentIndex(
            2
            if p["conf"] and not p["ops"] and not needs_git
            else (0 if p["git"] else (1 if p["online"] else 3))
        )
        self.needs_git = needs_git
        self.need_base = any(p.get("base", {}).get(k) != v for k, v in p["equal"].items())
        self.go.setEnabled(bool(needs_git or p["ops"] or p["dirs"] or self.need_base))
        if (
            not p["errors"]
            and not needs_git
            and not p["ops"]
            and not p["dirs"]
            and not p["conf"]
            and not p["deleted"]
        ):
            self.status.setText(
                "扫描完成   ·   所选范围已对齐"
                + ("，点击「一键同步」保存初始记录" if self.need_base else "")
            )

    def choice_changed(self, key, i):
        pick = self.picks[key]
        method = pick.currentData()
        item = self.conf.item(i, 0)
        text = "冲突"
        if method == "latest":
            src = latest_source(self.plan["files"], key)
            text = {"desktop": "台式 → 笔记本", "laptop": "笔记本 → 台式", None: "同时间 · 跳过"}[
                src
            ]
        item.setText("  " + text + "  ")
        item.setToolTip(text)
        item.setForeground(QColor("#006c59" if "→" in text else "#ae4c14"))
        self.count_choices()

    def choices(self):
        return {
            k: b.currentData()
            for k, b in self.picks.items()
            if b.currentData() != "skip"
            and (b.currentData() != "latest" or latest_source(self.plan["files"], k))
        }

    def count_choices(self):
        n = len(self.choices()) if self.plan else 0
        self.fix.setText(f"只处理所选冲突（{n}）")
        self.fix.setEnabled(bool(n) and bool(self.plan))

    def assign(self):
        selected = self.conf.selectionModel().selectedRows()
        if not selected:
            QMessageBox.information(self, "选择文件", "先在文件路径列选中要批量设置的行。")
            return
        for it in selected:
            b = self.conf.cellWidget(it.row(), 4)
            if b is None:
                continue
            idx = b.findData(self.batch.currentData())
            if idx >= 0:
                b.setCurrentIndex(idx)

    def resolve(self):
        p = self.plan
        actions = self.choices()
        if not p or not actions:
            return
        lines = []
        for k, act in actions.items():
            if act == "latest":
                direction = (
                    "台式机 → 笔记本"
                    if latest_source(p["files"], k) == "desktop"
                    else "笔记本 → 台式机"
                )
                lines.append(direction + "（较新） · " + k)
            else:
                lines.append(ACTIONS[act] + " · " + k)
            if act == "both":
                lines.append("  另存为 " + copy_name(k, p["files"]["laptop"][k]))
        prompt = QMessageBox(self)
        prompt.setWindowTitle("确认处理冲突")
        prompt.setIcon(QMessageBox.Question)
        prompt.setText(f"处理选好的 {len(actions)} 个文件？")
        resolved = [
            latest_source(p["files"], k) if act == "latest" else act for k, act in actions.items()
        ]
        stats = "，".join(
            f"{label} {resolved.count(a)} 个"
            for a, label in [
                ("desktop", "台式机 → 笔记本"),
                ("laptop", "笔记本 → 台式机"),
                ("both", "保留两份"),
            ]
            if a in resolved
        )
        if "both" in resolved:
            stats += "\n保留两份时，原名采用台式机版本，笔记本版本另存为副本。"
        if "latest" in actions.values():
            stats += "\n已按修改时间逐项判断，展开详情可查看每个文件的方向。"
        prompt.setInformativeText(
            stats + "\n\n覆盖前自动备份，保留 15 天。仅处理所选文件，不执行 Git 操作。"
        )
        prompt.setDetailedText("\n".join(lines))
        confirm = prompt.addButton("确认处理", QMessageBox.AcceptRole)
        cancel = prompt.addButton("取消", QMessageBox.RejectRole)
        prompt.setDefaultButton(cancel)
        prompt.exec()
        if prompt.clickedButton() == confirm:
            self.run_action(p, lambda s: s.resolve(p, actions), False)

    def apply(self):
        if self.plan and self.choices():
            QMessageBox.information(
                self,
                "已选择冲突处理方式",
                "请先点「只处理所选冲突」，或者把处理方式改回「暂时跳过」。",
            )
            self.tabs.setCurrentIndex(2)
            return
        p = self.plan
        if not p:
            return
        msg = self.summary.text() + "\n\n"
        if p["git"]:
            msg += "提交预览中的文本改动，更新 .gitignore，合并 main 并推送到各仓库原远端。公开仓库的提交会公开可见。\n"
        if p["files"]:
            msg += "覆盖前自动备份，保留 15 天。冲突和单边删除会跳过。\n"
        if not p["online"]:
            msg += "另一台电脑未连接，本次只处理本机 Git。\n"
        if self.keynames:
            msg += "\n以下敏感文件会进入私有仓库历史：\n" + "\n".join(self.keynames) + "\n"
        if (
            QMessageBox.question(
                self,
                "确认本次同步",
                msg + "\n现在同步吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        self.run_action(p, lambda s: s.apply(p, True), True)

    def run_action(self, plan, job, fetch_remote):
        args = (plan["mode"], list(plan["selected"]), self.keys.isChecked(), fetch_remote)
        self.start(job, self.finished, refresh=args)

    def finished(self, p):
        result, failed = self.report
        self.display(p)
        details = self.info.toPlainText()
        label = "操作结果\n" + "\n".join(result + ["未完成 · " + x for x in failed])
        self.info.setPlainText(label + "\n\n刷新后的检查记录\n" + details)
        issues = len(p["errors"])
        when = time.strftime("%H:%M:%S")
        if failed or issues:
            self.tabs.setCurrentIndex(3)
            self.status.setText(
                f"{when}  已复查   ·   未完成 {len(failed)} 项   ·   检查提示 {issues} 条，见详细记录"
            )
            if issues:
                self.summary.setText("部分状态未能核实   ·   " + self.summary.text())
        else:
            pending = bool(self.needs_git or p["ops"] or p["dirs"] or p["conf"] or p["deleted"])
            if p["ops"] or p["dirs"]:
                self.tabs.setCurrentIndex(1)
            elif p["conf"] or p["deleted"]:
                self.tabs.setCurrentIndex(2)
            elif self.needs_git:
                self.tabs.setCurrentIndex(0)
            else:
                self.tabs.setCurrentIndex(3)
            self.status.setText(
                when
                + "  已自动刷新   ·   "
                + ("仅显示剩余差异" if pending else "所选范围已对齐")
                + "   ·   本次结果见「详细记录」"
            )

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
            self.status.setText("正在处理，请完成后再关闭。")
        else:
            event.accept()


if __name__ == "__main__":
    gui_mutex = acquire(WINDOW_TITLE)
    if gui_mutex is None:
        sys.exit(0)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(CSS)
    icon = c.HOME / ("app" if getattr(sys, "frozen", False) else "src") / "app.ico"
    app.setWindowIcon(QIcon(str(icon)))
    from setup_dialog import configure

    try:
        if not c.configure() or "--setup" in sys.argv:
            if not configure(c.CONFIG_FILE, c.CONFIG):
                sys.exit(0)
            c.configure()
    except (ValueError, OSError) as exc:
        QMessageBox.critical(None, "配置错误", f"{exc}\n请检查 config.json 或移走它后重新启动。")
        sys.exit(1)
    if "--test" not in sys.argv and "--preview" not in sys.argv:
        try:
            with c.lock():
                pass
        except (RuntimeError, OSError):
            pass
    w = Window()
    w.show()
    if "--preview" in sys.argv:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(200, w.preview)
    if "--test" in sys.argv:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(500, app.quit)
    sys.exit(app.exec())
