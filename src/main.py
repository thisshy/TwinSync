from pathlib import Path

from PySide6.QtCore import QProcess, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QSizePolicy

import network_info
from appearance import (
    apply_theme,
    button,
    icon,
    label,
    panel,
    read_prefs,
    recolor_buttons,
    tone,
    write_prefs,
)
from cx_dialog import CodexDialog
from dialogs import Backups, Scopes, Settings
from journal_ui import HistoryDialog
from overview import Overview, build_stats

TABS = ("同步总览", "文件", "冲突与删除", "Git 仓库", "详细记录")
import sys
import time
import traceback

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import core as c
import file_changes as fc
from single_window import acquire
from sync import LABEL, Session, copy_name, latest_source, size
from sync_confirmation import confirm_sync
from worker import VERSION

WINDOW_TITLE = f"TwinSync {VERSION}  ·  桌面同步"
ACTIONS = {
    "skip": "暂时跳过",
    "latest": "以修改时间最新的为准",
    "desktop": "以台式机为准",
    "laptop": "以笔记本为准",
    "both": "保留两份",
    "restore": "恢复缺失文件",
    "remove": "同步删除（永久）",
}


class Task(QThread):
    status = Signal(str)
    route = Signal(str)
    result = Signal(object)
    applied = Signal(object)
    progress = Signal(object)

    def __init__(self, job, refresh=None):
        super().__init__()
        self.job = job
        self.refresh = refresh

    def run(self):
        try:
            with Session(self.status.emit) as s:
                self.route.emit(s.route if isinstance(s.route, str) else "")
                s.progress = lambda a, b, speed: self.progress.emit((a, b, speed))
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
            it.setForeground(QColor("#" + tone(3 if v in ("冲突", "单边删除", "需处理") else 0)[0]))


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
        self.resize(1120, 700)
        self.setMinimumSize(955, 630)
        self.prefs = read_prefs()
        if "last" not in self.prefs:
            for entry in reversed(c.history().splitlines()):
                if "  文件传输 " in entry and entry[:4].isdecimal():
                    self.prefs["last"] = entry[5:16]
                    break
        self.selection = self.prefs.get("scope", [])
        self.folders = c.folders()
        self.known_dirs = []
        self.task = None
        self.busy = False
        self.online = None
        self.states = {}
        self.keynames = []
        self.route = ""
        w = QWidget()
        w.setObjectName("canvas")
        self.setCentralWidget(w)
        v = QVBoxLayout(w)
        v.setContentsMargins(23, 15, 23, 13)
        v.setSpacing(9)
        h = QHBoxLayout()
        v.addLayout(h)
        h.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(QSize(38, 38), self.devicePixelRatioF()))
        h.addWidget(logo)
        h.addWidget(label("TwinSync", "brand"))
        h.addWidget(label("v" + VERSION, "pill"))
        h.addStretch()
        self.badge = label("检测连接中", "small")
        h.addWidget(self.badge)
        h.addSpacing(5)
        self.log = button("历史", "history", "plain")
        self.vault = button("旧备份", "backup", "plain")
        self.config = button("设置", "settings", "plain")
        self.codex = button("Codex", "branch", "link")
        self.codex.setToolTip("同步最近两周的 Codex 主对话、规则、记忆与自定义技能")
        self.vault.setVisible(c.has_legacy_backups("backups"))
        self.vault.setToolTip("仅供恢复旧版留下的文件。新同步直接覆盖。")
        self.codex.clicked.connect(self.open_codex)
        for b in (self.codex, self.log, self.vault, self.config):
            h.addWidget(b)
        tools, bar = panel("toolbar", 10, 9, False)
        v.addWidget(tools)
        self.mode = QComboBox()
        self.mode.addItems(["全部同步", "仅 Git 仓库", "仅本地文件"])
        self.mode.setCurrentIndex(self.prefs.get("mode", 0))
        self.scope = button("全部目录", "folder")
        self.keys = QCheckBox(self)
        self.keys.hide()
        self.scan = button("扫描差异", "scan", "primary")
        self.go = button("一键同步", "sync")
        self.switch = button("切换到" + LABEL[c.OTHER], c.OTHER, "link")
        self.switch.setToolTip("按当前目录范围核对文件、仓库和 Codex，复查后切换工作设备。")
        self.switch.clicked.connect(lambda: self.open_codex(True))
        self.scope_title()
        bar.addWidget(self.mode)
        bar.addWidget(self.scope)
        bar.addWidget(self.switch)
        bar.addStretch()
        self.private = label("允许提交私有库密钥", "strong")
        self.private.setStyleSheet("color:#cc741b")
        self.private.hide()
        bar.addWidget(self.private)
        bar.addWidget(self.scan)
        bar.addWidget(self.go)
        build_stats(self, v)
        h = QHBoxLayout()
        v.addLayout(h)
        self.flag = label()
        h.addWidget(self.flag)
        self.summary = label("", "strong")
        self.summary.setWordWrap(True)
        h.addWidget(self.summary, 1)
        self.recent = label("", "small")
        h.addWidget(self.recent)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)
        self.overview = Overview(self)
        self.repos = table(["状态", "仓库", "台式机", "笔记本", "远端 main"], 1)
        self.files = table(["方向", "文件路径", "大小", "操作"], 1)
        self.files.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.files.setTextElideMode(Qt.ElideMiddle)
        self.files.itemChanged.connect(self.count_files)
        self.filePane = QWidget()
        layout = QVBoxLayout(self.filePane)
        layout.setContentsMargins(0, 10, 0, 0)
        rowbar = QHBoxLayout()
        layout.addLayout(rowbar)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索文件名、路径或扩展名")
        self.search.setClearButtonEnabled(True)
        rowbar.addWidget(self.search, 1)
        self.direction = QComboBox()
        self.direction.addItems(["全部方向", "台式机 → 笔记本", "笔记本 → 台式机"])
        self.kind = QComboBox()
        self.kind.addItems(["所有类型", "图片", "文档", "代码与文本", "其他", "目录"])
        self.weight = QComboBox()
        self.weight.addItems(["所有大小", "< 1 MB", "1 – 100 MB", "≥ 100 MB"])
        for b in (self.direction, self.kind, self.weight):
            rowbar.addWidget(b)
            b.currentIndexChanged.connect(self.filter_files)
        self.search.textChanged.connect(self.filter_files)
        for name, on in [("全选可见", True), ("取消可见", False)]:
            b = button(name)
            b.clicked.connect(lambda _, check=on: self.tick_visible(check))
            rowbar.addWidget(b)
        layout.addWidget(self.files, 1)
        self.selection_hint = label("", "small")
        layout.addWidget(self.selection_hint)
        self.conf = table(
            ["勾选 / 状态", "文件路径", "台式机 · 修改时间", "笔记本 · 修改时间", "处理方式"], 1
        )
        self.conf.setSelectionMode(QAbstractItemView.NoSelection)
        self.conf.itemChanged.connect(self.count_choices)
        self.conf.setTextElideMode(Qt.ElideMiddle)
        self.conf.verticalHeader().setDefaultSectionSize(53)
        self.conf.horizontalHeader().setSectionResizeMode(4, QHeaderView.Fixed)
        self.conf.setColumnWidth(4, 204)
        self.confPane = QWidget()
        layout = QVBoxLayout(self.confPane)
        layout.setContentsMargins(0, 10, 0, 0)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        self.select_conf = QCheckBox("全选")
        self.select_conf.setToolTip("勾选全部冲突和单边删除。勾选后仍需要指定处理方式。")
        self.select_conf.clicked.connect(self.check_conflicts)
        self.select_shortcut = QShortcut(QKeySequence.SelectAll, self.confPane)
        self.select_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self.select_shortcut.activated.connect(lambda: self.check_conflicts(True))
        tools.addWidget(self.select_conf)
        self.batch = QComboBox()
        for key, name in ACTIONS.items():
            self.batch.addItem(name, key)
        tools.addWidget(self.batch)
        assign = button("应用到勾选行")
        assign.clicked.connect(self.assign)
        tools.addWidget(assign)
        self.checked_hint = label("", "small")
        tools.addWidget(self.checked_hint)
        tools.addStretch()
        self.fix = button("处理选中项", "", "primary")
        self.fix.clicked.connect(self.resolve)
        tools.addWidget(self.fix)
        layout.addWidget(self.conf)
        layout.addWidget(
            label(
                "已勾选的红色删除项随一键同步执行。取消勾选可跳过，选「恢复缺失文件」可补回原件。",
                "small",
            )
        )
        self.info = QPlainTextEdit()
        self.info.setReadOnly(True)
        for tab, t in zip(
            (self.overview, self.filePane, self.confPane, self.repos, self.info), TABS
        ):
            self.tabs.addTab(tab, t)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        v.addWidget(self.bar)
        self.bar.hide()
        h = QHBoxLayout()
        v.addLayout(h)
        self.status = label("", "small")
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        h.addWidget(self.status, 1)
        self.rate = label("", "small")
        h.addWidget(self.rate)
        self.device = label("本机  " + LABEL[c.SIDE], "small")
        h.addSpacing(10)
        h.addWidget(self.device)
        self.mode.currentIndexChanged.connect(self.reset)
        self.mode.currentIndexChanged.connect(self.remember)
        self.keys.toggled.connect(self.reset)
        self.scope.clicked.connect(self.choose)
        self.scan.clicked.connect(self.preview)
        self.go.clicked.connect(self.apply)
        self.log.clicked.connect(self.logs)
        self.config.clicked.connect(self.settings)
        self.vault.clicked.connect(self.backups)
        self.probe = QProcess(self)
        self.probe.finished.connect(self.probe_done)
        self.ping = QProcess(self)
        self.ping.finished.connect(self.route_done)
        self.pulse = QTimer(self)
        self.pulse.setInterval(30000)
        self.pulse.timeout.connect(self.check_connection)
        apply_theme(self, self.prefs.get("dark", False))
        self.reset()

    def boot(self):
        self.pulse.start()
        if self.prefs.get("auto", True):
            self.preview()
        else:
            self.check_connection()

    def check_connection(self):
        if self.busy or self.probe.state() != QProcess.NotRunning:
            return
        self.probe.start(
            "ssh.exe",
            [
                "-T",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "ConnectTimeout=5",
                c.CONFIG["peer"],
                "hostname",
            ],
        )
        QTimer.singleShot(9000, self.probe, self.probe.kill)

    def probe_done(self, code, *args):
        hostname = (
            bytes(self.probe.readAllStandardOutput()).decode("utf8", "replace").strip().lower()
        )
        self.probe.readAllStandardError()
        if self.busy or not self.pulse.isActive():
            return
        ok = code == 0 and bool(hostname)
        if self.plan and ok != self.plan["online"]:
            self.reset()
            self.summary.setText("设备连接已变化，请重新扫描。")
        self.set_online(ok)
        if ok and self.ping.state() == QProcess.NotRunning:
            self.ping.start("tailscale.exe", network_info.ping_args())
            QTimer.singleShot(7500, self.ping, self.ping.kill)

    def route_done(self, *args):
        text = bytes(self.ping.readAllStandardOutput()).decode("utf8", "replace")
        self.ping.readAllStandardError()
        if self.online and not self.busy:
            self.set_route(network_info.route(text))

    def set_route(self, value):
        self.route = value
        if self.online:
            self.set_online(True)

    def set_online(self, online):
        self.online = online
        fg, bg = tone(0 if online else 3 if online is False else 4)
        text = "两台在线" if online else "仅本机" if online is False else "正在连接"
        if online is False:
            self.route = ""
        if online and self.route:
            text += "    ·    " + self.route
        self.badge.setText("●   台式机   ⇄   笔记本    ·    " + text)
        self.badge.setStyleSheet(
            f"color:#{fg};background:#{bg};padding:7px 13px;border-radius:14px;font-weight:600"
        )
        self.badge.setToolTip(
            "通过 SSH 确认设备。Tailscale 链路与往返延迟按最近一次探测显示，空闲时每 30 秒更新。"
        )

    def remember(self):
        self.prefs.update(mode=self.mode.currentIndex(), scope=self.selection)
        try:
            write_prefs(self.prefs)
        except OSError as e:
            self.status.setText("偏好设置未保存 · " + str(e))

    def scope_title(self):
        names = ["桌面散放文件" if k == "." else k for k in self.selection]
        title = (
            names[0] if len(names) == 1 else f"已选 {len(names)} 个目录" if names else "全部目录"
        )
        self.scope.setText(title if len(title) <= 24 else "…" + title[-22:])
        self.scope.setToolTip("\n".join(names) or "选择同步范围，包括普通文件夹的子目录")

    def reset(self):
        self.plan = None
        self.go.setEnabled(False)
        self.picks = {}
        self.fix.setEnabled(False)
        self.needs_git = self.need_base = False
        self.keys.setEnabled(not self.busy)
        self.private.setVisible(self.keys.isChecked())
        for t in (self.repos, self.files, self.conf):
            t.setRowCount(0)
        for r in c.REPOS:
            if not self.selection or r in self.selection:
                row(self.repos, "待扫描", r, "—", "—", "—")
        self.info.clear()
        self.selection_hint.clear()
        self.checked_hint.clear()
        self.select_conf.setChecked(False)
        for i, name in enumerate(TABS):
            self.tabs.setTabText(i, name)
        self.summary.setText("扫描后可查看同步方向和文件清单，确认后才会传输或提交。")
        self.status.setText("桌面目录  " + str(c.ROOT))
        self.flag.clear()
        self.overview.display()
        self.recent.setText("上次同步  " + self.prefs.get("last", "暂无记录"))
        self.tabs.setCurrentIndex(0)
        self.emphasis(False)

    def emphasis(self, ready):
        for b, on in [(self.scan, not ready), (self.go, ready)]:
            b.setObjectName("primary" if on else "")
            b.style().unpolish(b)
            b.style().polish(b)
        recolor_buttons(self)

    def settings(self):
        dlg = Settings(self)
        if dlg.exec():
            self.prefs.update(auto=dlg.auto.isChecked(), dark=dlg.dark.isChecked())
            self.remember()
            apply_theme(self, self.prefs["dark"])
            self.keys.setChecked(dlg.keys.isChecked())
            self.set_online(self.online)
            self.overview.display(self.plan, self.states if self.plan else {})

    def open_codex(self, switch=False):
        if self.busy:
            return
        self.pulse.stop()
        try:
            dialog = CodexDialog(self, switch)
            dialog.exec()
            if dialog.changed_data and switch:
                self.reset()
                self.summary.setText("切换流程已结束，结果可在历史中查看。请重新扫描桌面差异。")
            dialog.deleteLater()
        finally:
            self.pulse.start()

    def backups(self):
        try:
            dlg = Backups(self)
            dlg.exec()
            if dlg.updated:
                self.reset()
                self.preview()
        except Exception as e:
            QMessageBox.warning(self, "无法读取本机备份", str(e))

    def choose(self):
        dlg = Scopes(self)
        if dlg.exec():
            self.selection = sorted(dlg.chosen)
            self.scope_title()
            self.reset()
            self.remember()

    def logs(self):
        dlg = HistoryDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def start(self, job, callback, refresh=None):
        if self.busy:
            return
        self.report = None
        self.busy = True
        self.bar.show()
        self.bar.setRange(0, 0)
        self.go.setEnabled(False)
        for b in (
            self.keys,
            self.mode,
            self.scan,
            self.scope,
            self.config,
            self.vault,
            self.codex,
            self.switch,
            self.filePane,
            self.confPane,
        ):
            b.setEnabled(False)
        self.summary.setText("正在扫描所选目录…" if refresh is None else "正在执行已确认的操作…")
        self.flag.clear()
        self.task = Task(job, refresh)
        self.task.status.connect(self.show_progress)
        self.task.route.connect(self.set_route)
        self.task.progress.connect(self.transfer_progress)
        self.task.applied.connect(self.action_result)
        self.callback = callback
        self.task.result.connect(self.done)
        self.task.start()

    def show_progress(self, msg):
        self.status.setText(("自动复查 · " if self.report is not None else "") + msg[:110])
        self.status.setToolTip(msg)

    def transfer_progress(self, values):
        current, total, speed = values
        if not total:
            return
        self.bar.setRange(0, 1000)
        self.bar.setValue(min(1000, int(1000 * current / total)))
        seconds = max(0, int((total - current) / speed)) if speed else 0
        left = f"   ·   预计 {seconds // 60} 分 {seconds % 60} 秒" if speed else ""
        self.rate.setText(f"{current / total:.0%}   ·   {size(speed)}/s" + left)

    def action_result(self, report):
        self.report = report
        result, failed = report
        self.reset()
        self.tabs.setCurrentIndex(4)
        self.bar.setRange(0, 0)
        self.rate.clear()
        self.summary.setText(result[-1] + "   ·   正在复查…")
        self.info.setPlainText("\n".join(result + ["未完成 · " + x for x in failed]))
        self.status.setText("正在核对两端最新状态…")

    def done(self, result):
        self.task.wait()
        self.busy = False
        self.bar.hide()
        self.rate.clear()
        for b in (
            self.keys,
            self.mode,
            self.scan,
            self.scope,
            self.config,
            self.vault,
            self.codex,
            self.switch,
            self.filePane,
            self.confPane,
        ):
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
        if self.busy:
            return
        self.remember()
        args = (
            ["all", "git", "files"][self.mode.currentIndex()],
            list(self.selection),
            self.keys.isChecked(),
        )
        self.reset()
        self.set_online(None)
        self.start(lambda session: session.scan(*args), self.display)

    def display(self, p):
        self.plan = p
        self.folders = p["folders"]
        self.picks = {}
        self.states = {}
        self.known_dirs = sorted(set(self.known_dirs) | set(p.get("tree", [])))
        self.set_online(p["online"])
        for t in (self.repos, self.files, self.conf):
            t.setRowCount(0)
        self.files.blockSignals(True)
        self.files.setUpdatesEnabled(False)
        self.search.clear()
        for box in (self.direction, self.kind, self.weight):
            box.setCurrentIndex(0)
        lines = list(p["errors"])
        self.keynames = []
        lines.extend("已核对链接目录 · " + k for k in p.get("linked", []))
        lines.extend("跳过受保护路径 · " + k for k in p.get("blocked", []))
        if p.get("line_only"):
            lines.append(f"仅换行不同的 {len(p['line_only'])} 个文件按相同处理。")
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
            self.states[r] = tag
            row(
                self.repos,
                tag,
                r,
                git_label(pair.get("desktop")),
                git_label(pair.get("laptop")),
                ref[:7] or "—",
            )
        self.needs_git = any(x not in ("已对齐", "需处理") for x in self.states.values())
        self.need_base = any(p.get("base", {}).get(k) != v for k, v in p["equal"].items())
        for old, new, side in p.get("moves", ()):
            update = fc.changed(p, old, new, side)
            n = p["files"][side][new][1] if update else 0
            self.file_entry(new, side, n, fc.action(p, old, new, side))
            i = self.files.rowCount() - 1
            path = self.files.item(i, 1)
            path.setText("  " + old + "  →  " + new)
            path.setToolTip(old + "  →  " + new)
            if update:
                self.files.item(i, 2).setToolTip("传输新版，校验成功后移除旧路径")
            else:
                self.files.item(i, 2).setText("  无需传输  ")
                self.files.item(i, 2).setToolTip("接收端直接改名或移动，无需传输文件内容")
        for k, s in p["ops"]:
            dst = "laptop" if s == "desktop" else "desktop"
            n = p["files"][s][k][1]
            self.file_entry(k, s, n, "直接覆盖" if k in p["files"][dst] else "新增")
        for k, d in p["dirs"]:
            self.file_entry(k, "desktop" if d == "laptop" else "laptop", 0, "新建目录")
        self.files.blockSignals(False)
        self.files.setUpdatesEnabled(True)
        self.conf.blockSignals(True)
        proposed = set(p.get("removals", ()))
        for tag, files in [("冲突", p["conf"]), ("单边删除", p["deleted"])]:
            for k in files:

                def desc(s):
                    info = p["files"][s].get(k)
                    if not info:
                        return "缺失"
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info[2] // 10**9))
                    return stamp + "\n  " + size(info[1]) + " · " + info[0][:7]

                row(self.conf, tag, k, desc("desktop"), desc("laptop"), "")
                pick = QComboBox()
                i = self.conf.rowCount() - 1
                self.conf.item(i, 0).setCheckState(Qt.Unchecked)
                self.conf.item(i, 0).setForeground(self.conflict_color(tag == "单边删除"))
                for col, side in enumerate(("desktop", "laptop"), 2):
                    meta = p["files"][side].get(k)
                    if meta:
                        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(meta[2] // 10**9))
                        self.conf.item(i, col).setToolTip(f"{stamp}.{meta[2] % 10**9:09d}")
                for act, name in ACTIONS.items():
                    if act != "skip" and (tag == "单边删除") != (act in ("restore", "remove")):
                        continue
                    if act in LABEL and k not in p["files"][act]:
                        continue
                    if act in ("both", "latest") and any(k not in d for d in p["files"].values()):
                        continue
                    pick.addItem(name, act)
                self.picks[k] = pick
                self.conf.setCellWidget(i, 4, pick)
                if k in proposed:
                    pick.setCurrentIndex(pick.findData("remove"))
                    side = "desktop" if k in p["files"]["desktop"] else "laptop"
                    cell = self.conf.item(i, 0)
                    cell.setText("  删除 · " + LABEL[side] + "  ")
                    cell.setCheckState(Qt.Checked)
                pick.currentIndexChanged.connect(lambda _, key=k, i=i: self.choice_changed(key, i))
        self.conf.blockSignals(False)
        self.count_choices()
        self.info.setPlainText(
            "\n".join(lines + self.keynames) or "没有待处理的 Git 修改或扫描提示。"
        )
        for i, n in ((1, self.files.rowCount()), (2, self.conf.rowCount()), (3, len(p["git"]))):
            self.tabs.setTabText(i, f"{TABS[i]}  {n}")
        self.overview.display(p, self.states)
        self.filter_files()
        self.status.setText("扫描完成   ·   " + time.strftime("%H:%M:%S") + "   ·   未执行同步")
        pending = self.files.rowCount() or self.conf.rowCount() or self.needs_git
        if p["errors"]:
            self.summary.setText(
                f"有 {len(p['errors'])} 条提示，部分状态尚未核实，请查看详细记录。"
            )
            self.flag.setPixmap(icon("alert", "#" + tone(3)[0]).pixmap(20, 20))
        elif not pending:
            self.summary.setText(
                ("所选仓库已对齐" if p["mode"] == "git" else "所选范围已对齐")
                + ("，请保存初始同步记录。" if self.need_base else "，没有待处理的差异。")
            )
            self.status.setText("扫描完成   ·   所选范围已对齐")
            self.flag.setPixmap(icon("check", "#" + tone()[0]).pixmap(20, 20))
        else:
            self.flag.setPixmap(icon("sync", "#" + tone()[0]).pixmap(20, 20))
            transfers = fc.transfers(p)
            where = (
                [f"{LABEL[s]}发出 {sum(1 for _, src in transfers if src == s)} 个" for s in LABEL]
                if transfers
                else []
            )
            if p["dirs"]:
                where.append(f"新建 {len(p['dirs'])} 个目录")
            if p.get("moves"):
                where.append(f"改名或移动 {len(p['moves'])} 项")
            if proposed:
                where.append(f"待删除 {len(proposed)} 项")
            if p["conf"] or len(p["deleted"]) > len(proposed):
                where.append("其余冲突需核对")
            self.summary.setText("    ·    ".join(where) or "请核对 Git 变更后再同步。")
        self.tabs.setCurrentIndex(
            1
            if self.files.rowCount()
            else 2
            if self.conf.rowCount()
            else 3
            if self.needs_git
            else 4
            if p["errors"]
            else 0
        )

    def file_entry(self, key, side, n, action):
        folder = action == "新建目录"
        dst = "laptop" if side == "desktop" else "desktop"
        ext = Path(key).suffix.lower()
        kind = (
            5
            if folder
            else 1
            if ext in (".jpg", ".jpeg", ".webp", ".png", ".svg", ".gif", ".tiff", ".bmp")
            else 2
            if ext in (".docx", ".pptx", ".xlsx", ".pdf", ".doc", ".ppt", ".xls", ".odt")
            else 3
            if c.textpath(key)
            else 4
        )
        row(
            self.files,
            LABEL[side] + " → " + LABEL[dst],
            key + ("/" if folder else ""),
            "—" if folder else size(n),
            action,
        )
        i = self.files.rowCount() - 1
        check = self.files.item(i, 0)
        check.setData(Qt.UserRole, (key, side, n, kind))
        check.setCheckState(Qt.Checked)
        self.files.item(i, 1).setIcon(
            icon(
                {1: "picture", 5: "folder", 3: "branch"}.get(kind, "file"),
                "#" + tone({1: 1, 2: 3, 3: 2}.get(kind, 0))[0],
                16,
            )
        )

    def filter_files(self):
        if self.files.signalsBlocked():
            return
        term = self.search.text().casefold().strip()
        d = self.direction.currentIndex()
        kind = self.kind.currentIndex()
        weight = self.weight.currentIndex()
        for i in range(self.files.rowCount()):
            k, s, n, t = self.files.item(i, 0).data(Qt.UserRole)
            match = (
                term in self.files.item(i, 1).text().casefold()
                and (not d or s == ("desktop" if d == 1 else "laptop"))
                and (not kind or kind == t)
                and (
                    not weight
                    or (t != 5 and weight == (1 if n < 2**20 else 2 if n < 100 * 2**20 else 3))
                )
            )
            self.files.setRowHidden(i, not match)
        self.count_files()

    def tick_visible(self, on):
        self.files.blockSignals(True)
        for i in range(self.files.rowCount()):
            if not self.files.isRowHidden(i):
                self.files.item(i, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.files.blockSignals(False)
        self.count_files()

    def checked(self):
        return [
            (i, self.files.item(i, 0).data(Qt.UserRole))
            for i in range(self.files.rowCount())
            if self.files.item(i, 0).checkState() == Qt.Checked
        ]

    def count_files(self, *_):
        if not self.plan:
            return
        items = self.checked()
        hidden = sum(self.files.isRowHidden(i) for i, x in items)
        total = sum(x[2] for i, x in items)
        hint = f"已选 {len(items)} / {self.files.rowCount()} 项   ·   {size(total)}"
        if hidden:
            hint += f"   ·   其中 {hidden} 项被筛选隐藏，仍会同步"
        removals = self.chosen_deletions()
        if removals:
            hint += f"   ·   另有 {len(removals)} 项永久删除，见「冲突与删除」"
        self.selection_hint.setText(hint)
        ready = bool(items or removals or self.needs_git or self.need_base)
        self.go.setEnabled(ready and not self.busy)
        self.go.setText(
            "保存同步记录"
            if self.need_base and not items and not removals and not self.needs_git
            else "一键同步"
        )
        self.emphasis(ready)

    def chosen_deletions(self):
        choices = self.choices()
        return [key for key in self.plan.get("removals", ()) if choices.get(key) == "remove"]

    def selected_plan(self):
        chosen = {x[0] for _, x in self.checked()}
        p = self.plan
        return dict(
            p,
            ops=[x for x in p["ops"] if x[0] in chosen],
            dirs=[x for x in p["dirs"] if x[0] in chosen],
            moves=[x for x in p.get("moves", ()) if x[1] in chosen],
            removals=self.chosen_deletions(),
        )

    def conflict_color(self, deleted):
        red = "#ff8585" if QApplication.instance().property("twDark") else "#c0393d"
        return QColor(red if deleted else "#" + tone(3)[0])

    def choice_changed(self, key, i):
        method = self.picks[key].currentData()
        self.conf.blockSignals(True)
        item = self.conf.item(i, 0)
        text = "单边删除" if key in self.plan["deleted"] else "冲突"
        if method == "latest":
            src = latest_source(self.plan["files"], key)
            text = {"desktop": "台式 → 笔记本", "laptop": "笔记本 → 台式", None: "同时间 · 跳过"}[
                src
            ]
        if method in ("restore", "remove"):
            present = "desktop" if key in self.plan["files"]["desktop"] else "laptop"
            text = (
                "删除 · " + LABEL[present]
                if method == "remove"
                else "恢复至" + ("笔记本" if present == "desktop" else "台式机")
            )
        item.setText("  " + text + "  ")
        item.setToolTip(text)
        item.setCheckState(Qt.Checked if method != "skip" else Qt.Unchecked)
        item.setForeground(self.conflict_color(key in self.plan["deleted"]))
        self.conf.blockSignals(False)
        self.count_choices()

    def choices(self):
        return {
            k: b.currentData()
            for i, (k, b) in enumerate(self.picks.items())
            if self.conf.item(i, 0).checkState() == Qt.Checked
            and b.currentData() != "skip"
            and (b.currentData() != "latest" or latest_source(self.plan["files"], k))
        }

    def count_choices(self, *_):
        n = len(self.choices()) if self.plan else 0
        ticked = sum(
            self.conf.item(i, 0).checkState() == Qt.Checked for i in range(self.conf.rowCount())
        )
        self.select_conf.setChecked(ticked > 0 and ticked == self.conf.rowCount())
        self.checked_hint.setText(f"已勾选 {ticked} 项，跳过 {ticked - n} 项" if ticked else "")
        self.fix.setText(f"执行已设操作（{n}）")
        self.fix.setEnabled(bool(n) and bool(self.plan))
        if self.plan and not self.files.signalsBlocked():
            self.count_files()

    def check_conflicts(self, checked):
        self.conf.blockSignals(True)
        for i in range(self.conf.rowCount()):
            self.conf.item(i, 0).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.conf.blockSignals(False)
        self.count_choices()

    def assign(self):
        selected = [
            i
            for i in range(self.conf.rowCount())
            if self.conf.item(i, 0).checkState() == Qt.Checked
        ]
        if not selected:
            QMessageBox.information(self, "选择文件", "先勾选要批量设置的行。")
            return
        for i in selected:
            b = self.conf.cellWidget(i, 4)
            idx = b.findData(self.batch.currentData())
            if idx >= 0:
                b.setCurrentIndex(idx)

    def resolve(self):
        p = self.plan
        actions = self.choices()
        if not p or not actions:
            return
        lines = []
        deletes = []
        for k, act in actions.items():
            if act == "latest":
                direction = (
                    "台式机 → 笔记本"
                    if latest_source(p["files"], k) == "desktop"
                    else "笔记本 → 台式机"
                )
                lines.append(direction + "（较新） · " + k)
            elif act in ("remove", "restore"):
                present = "desktop" if k in p["files"]["desktop"] else "laptop"
                if act == "remove":
                    deletes.append(LABEL[present] + " · " + k)
                    lines.append("删除 " + deletes[-1])
                else:
                    lines.append("从" + LABEL[present] + "恢复 · " + k)
            else:
                lines.append(ACTIONS[act] + " · " + k)
            if act == "both":
                lines.append("  另存为 " + copy_name(k, p["files"]["laptop"][k]))
        stats = "覆盖或删除后无法撤销。此操作不执行 Git。"
        if "both" in actions.values():
            stats += "\n保留两份时，原名采用台式机版本，笔记本版本另存为副本。"
        if "latest" in actions.values():
            stats += "\n已按修改时间逐项判断，展开详情可查看传输方向。"
        if confirm_sync(
            self, "确认处理冲突与删除", f"处理所选的 {len(actions)} 个文件？", stats, lines, deletes
        ):
            self.run_action(p, lambda s: s.resolve(p, actions), False)

    def apply(self):
        if not self.plan:
            return
        if self.choices().keys() - set(self.chosen_deletions()):
            QMessageBox.information(
                self, "已有单独处理选项", "请先处理冲突与删除，或把处理方式改回「暂时跳过」。"
            )
            self.tabs.setCurrentIndex(2)
            return
        p = self.selected_plan()
        transfers = fc.transfers(p)
        data = sum(p["files"][s][k][1] for k, s in transfers)
        msg = f"传输 {len(transfers)} 个文件，共 {size(data)}，新建 {len(p['dirs'])} 个目录。\n"
        edited = len(transfers) - len(p["ops"])
        direct = len(p["moves"]) - edited
        if direct:
            msg += f"接收端直接改名或移动 {direct} 个文件。\n"
        if edited:
            msg += f"其中 {edited} 个文件改名或移动并更新，新版校验成功后移除旧路径。\n"
        hidden = sum(self.files.isRowHidden(i) for i, x in self.checked())
        if hidden:
            msg += f"其中包含 {hidden} 个被筛选隐藏的勾选项。\n"
        if self.needs_git:
            msg += "将按预览提交并推送 main，公开仓库的提交会公开可见。\n"
        if self.need_base:
            msg += "记录内容一致的文件，供以后判断修改和删除。\n"
        if p["files"]:
            msg += "覆盖不留备份。未处理的冲突和未勾选的删除项会跳过。\n"
        if not p["online"]:
            msg += "另一台电脑未连接，本次只处理本机 Git。\n"
        if self.keynames:
            msg += "\n以下敏感文件会进入私有仓库历史\n" + "\n".join(self.keynames) + "\n"
        deletes = fc.deletion_list(p, p["removals"])
        details = [fc.describe(p, *move) for move in p["moves"]]
        details.extend(LABEL[s] + " 发出 · " + k for k, s in p["ops"])
        details.extend("新建 · " + k for k, s in p["dirs"])
        details.extend(r + " · " + tag for r, tag in self.states.items() if tag != "已对齐")
        if confirm_sync(self, "确认本次同步", "现在执行所选操作？", msg.strip(), details, deletes):
            self.run_action(p, lambda s: s.apply(p, True), True)

    def run_action(self, plan, job, fetch_remote):
        args = (plan["mode"], list(plan["selected"]), self.keys.isChecked(), fetch_remote)
        self.start(job, self.finished, args)

    def finished(self, p):
        result, failed = self.report
        self.display(p)
        details = self.info.toPlainText()
        report = "操作结果\n" + "\n".join(result + ["未完成 · " + x for x in failed])
        self.info.setPlainText(report + "\n\n复查记录\n" + details)
        if failed or p["errors"]:
            self.tabs.setCurrentIndex(4)
            self.status.setText(
                f"已复查   ·   未完成 {len(failed)} 项   ·   {len(p['errors'])} 条提示"
            )
            self.summary.setText("仍有项目未完成或无法核实，请查看详细记录。")
        else:
            self.prefs["last"] = time.strftime("%m-%d %H:%M")
            self.remember()
            self.recent.setText("上次同步  " + self.prefs["last"])
            pending = bool(
                self.needs_git
                or p["ops"]
                or p["dirs"]
                or p.get("moves")
                or p["conf"]
                or p["deleted"]
            )
            self.status.setText(
                "已自动复查   ·   "
                + ("仅显示剩余差异" if pending else "所选范围已对齐")
                + "   ·   本次结果见详细记录"
            )

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
            self.status.setText("正在处理，请完成后再关闭。")
        else:
            self.pulse.stop()
            if self.probe.state() != QProcess.NotRunning:
                self.probe.kill()
                self.probe.waitForFinished(1000)
            if self.ping.state() != QProcess.NotRunning:
                self.ping.kill()
                self.ping.waitForFinished(1000)
            event.accept()


if __name__ == "__main__":
    gui_mutex = acquire(WINDOW_TITLE)
    if gui_mutex is None:
        sys.exit(0)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(
        QIcon(
            str(
                (c.HOME / "app" / "app.ico")
                if getattr(sys, "frozen", False)
                else Path(__file__).with_name("app.ico")
            )
        )
    )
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
    if "--test" in sys.argv:
        QTimer.singleShot(500, app.quit)
    elif "--preview" in sys.argv:
        QTimer.singleShot(150, w.preview)
    else:
        QTimer.singleShot(150, w.boot)
    sys.exit(app.exec())
