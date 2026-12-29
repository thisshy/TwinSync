import threading
from pathlib import Path

from PySide6.QtCore import QByteArray, QSignalBlocker, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QSizePolicy

import route_ui
import routes
from appearance import (
    EmptyState,
    Picker,
    apply_theme,
    button,
    icon,
    label,
    paint_button,
    panel,
    read_prefs,
    tone,
    write_prefs,
)
from conflict_view import ACTIONS, ConflictTable
from cx_dialog import CodexDialog
from dialogs import Backups, Scopes, Settings
from file_view import GROUP_LIMIT, FileList
from journal_ui import HistoryDialog
from overview import Overview, build_stats, fit_stats
from preview_ui import (
    FileReview,
    RecordPane,
    RepositoryPane,
    action_counts,
    count_plan,
    repo_changes,
    report_text,
)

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
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import core as c
import file_changes as fc
import folder_roots as roots
from motion import FlowBar, MotionTabs, Transition, dissolve
from single_window import acquire
from sync import LABEL, Session, copy_name, latest_source, size
from sync_confirmation import confirm_sync
from visuals import Island
from worker import VERSION

WINDOW_TITLE = f"TwinSync {VERSION}  ·  双机同步"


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
        self.cancel_event = threading.Event()

    def run(self):
        try:
            with Session(self.status.emit) as s:
                self.route.emit(s.route if isinstance(s.route, str) else "")
                s.cancel_event = self.cancel_event
                s.progress = lambda a, b, speed: self.progress.emit((a, b, speed))
                if self.refresh is None:
                    out = self.job(s)
                else:
                    # Keep both locks until the new snapshot has been read. A partial
                    # operation may also change the trees, so refresh it just once.
                    try:
                        report = self.job(s)
                    except fc.StopRequested as exc:
                        report = (["已取消"], [str(exc)])
                    except Exception as e:
                        c.history(traceback.format_exc())
                        report = (["操作中断"], [str(e)])
                    self.counts = action_counts(getattr(s, "action_log", None))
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
        self.resize(1160, 748)
        self.setMinimumSize(955, 630)
        self.prefs = read_prefs()
        self.carry = None
        self.last_plan = None
        self.attempt = None
        self.last_actions = None
        self.attempt_actions = None
        self.started = 0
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
        v.setContentsMargins(22, 14, 22, 12)
        v.setSpacing(10)
        h = QHBoxLayout()
        v.addLayout(h)
        h.setSpacing(3)
        logo = QLabel()
        symbol = self.windowIcon()
        if symbol.isNull():
            symbol = icon("sync", "#008878", 36)
        logo.setPixmap(symbol.pixmap(QSize(36, 36), self.devicePixelRatioF()))
        h.addWidget(logo)
        h.addSpacing(4)
        h.addWidget(label("TwinSync", "brand"))
        h.addWidget(label("v" + VERSION, "pill"))
        h.addSpacing(10)
        self.activity = ""
        self.badge = Island()
        h.addWidget(self.badge, 1)
        self.theme_button = button("", "moon", "plain")
        self.theme_button.setFixedWidth(38)
        self.theme_button.clicked.connect(self.toggle_theme)
        self.log = button("历史", "history", "plain")
        self.vault = button("旧备份", "backup", "plain")
        self.config = button("设置", "settings", "plain")
        self.qingli = button("晴历", "calendar", "plain")
        self.qingli.setToolTip("单独检查晴历数据，点击同步晴历后才会合并")
        self.qingli.clicked.connect(self.open_qingli)
        self.zhiji = button("知己", "chat", "plain")
        self.zhiji.setToolTip("手动选择方向，用一台电脑的知己记录覆盖另一台")
        self.zhiji.clicked.connect(self.open_zhiji)
        self.codex = button("Codex", "terminal", "link")
        self.codex.setToolTip("同步最近两周的 Codex 主对话、规则、记忆与自定义技能")
        self.vault.setVisible(c.has_legacy_backups("backups"))
        self.vault.setToolTip("仅供恢复旧版留下的文件。新同步直接覆盖。")
        self.codex.clicked.connect(self.open_codex)
        for b in (
            self.qingli,
            self.zhiji,
            self.codex,
            self.log,
            self.vault,
            self.config,
            self.theme_button,
        ):
            if b is self.log:
                divider = QFrame()
                divider.setObjectName("rule")
                divider.setFixedSize(1, 20)
                h.addSpacing(4)
                h.addWidget(divider)
                h.addSpacing(4)
            h.addWidget(b)
        tools, bar = panel("toolbar", 10, 9, False)
        v.addWidget(tools)
        self.mode = Picker()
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
        self.manual_btn = button("手动同步", "manual")
        self.manual_btn.setToolTip("指定普通文件或 Codex 聊天的覆盖方向，单独删除所选副本")
        self.manual_btn.clicked.connect(self.open_manual)
        bar.addWidget(self.manual_btn)
        bar.addWidget(self.switch)
        bar.addStretch()
        self.private = label("允许提交私有库密钥", "strong")
        self.private.setObjectName("sensitive")
        self.private.hide()
        bar.addWidget(self.private)
        self.delete_notice = button("", "", "risk")
        self.delete_notice.clicked.connect(self.review_deletes)
        self.delete_notice.setToolTip("查看本次会永久删除的文件")
        bar.addWidget(self.delete_notice)
        bar.addWidget(self.scan)
        bar.addWidget(self.go)
        build_stats(self, v)
        h = QHBoxLayout()
        v.addLayout(h)
        self.flag = label()
        h.addWidget(self.flag)
        self.summary = label("", "strong")
        self.summary.setWordWrap(True)
        self.summary.setMinimumWidth(1)
        h.addWidget(self.summary, 1)
        self.recent = label("", "small")
        h.addWidget(self.recent)
        self.tabs = MotionTabs()
        v.addWidget(self.tabs, 1)
        self.overview = Overview(self)
        self.repos = table(["状态", "仓库", "台式机", "笔记本", "远端 main"], 1)
        self.files = FileList()
        self.files.changed.connect(self.count_files)
        self.filePane = QWidget()
        layout = QVBoxLayout(self.filePane)
        layout.setContentsMargins(0, 10, 0, 0)
        rowbar = QHBoxLayout()
        layout.addLayout(rowbar)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索文件名、路径或扩展名")
        self.search.setClearButtonEnabled(True)
        rowbar.addWidget(self.search, 1)
        self.direction = Picker()
        self.direction.addItems(["全部方向", "台式机 → 笔记本", "笔记本 → 台式机"])
        self.kind = Picker()
        self.kind.addItems(["所有类型", "图片", "文档", "代码与文本", "其他", "目录"])
        self.weight = Picker()
        self.weight.addItems(["所有大小", "< 1 MB", "1 – 100 MB", "≥ 100 MB"])
        for b in (self.direction, self.kind, self.weight):
            rowbar.addWidget(b)
            b.currentIndexChanged.connect(self.filter_files)
        self.search.textChanged.connect(self.filter_files)
        self.group = QCheckBox("按目录")
        self.group.setToolTip("按所在目录分组，组内可整体勾选")
        self.group.clicked.connect(self.regroup)
        self.fold = button("收起全部")
        self.fold.clicked.connect(self.fold_all)
        rowbar.addWidget(self.group)
        rowbar.addWidget(self.fold)
        self.find_key = QShortcut(QKeySequence.Find, self)
        self.find_key.activated.connect(self.focus_search)
        self.refresh_key = QShortcut(QKeySequence("F5"), self)
        self.refresh_key.activated.connect(self.preview)
        self.visible_buttons = []
        for name, on in [("全选可见", True), ("取消可见", False)]:
            b = button(name)
            b.clicked.connect(lambda _, check=on: self.tick_visible(check))
            self.visible_buttons.append(b)
            rowbar.addWidget(b)
        self.selection_hint = label("", "small")
        self.selection_hint.setWordWrap(True)
        picked = QHBoxLayout()
        layout.addLayout(picked)
        picked.addWidget(self.selection_hint, 1)
        self.review_files = button("查看已选", "", "link")
        self.review_files.clicked.connect(self.review_selection)
        self.clear_hidden = button("取消隐藏勾选")
        self.clear_hidden.clicked.connect(self.files.keep_visible)
        self.clear_hidden.setToolTip("只取消本页筛选或折叠藏起的文件和目录。保留 Git 与删除选项。")
        self.only_matches = button("只选匹配项")
        self.only_matches.clicked.connect(self.files.select_matching)
        self.only_matches.setToolTip(
            "勾选所有符合筛选条件的文件和目录，取消其他文件勾选。保留 Git 与删除选项。"
        )
        picked.addWidget(self.review_files)
        picked.addWidget(self.only_matches)
        picked.addWidget(self.clear_hidden)
        layout.addWidget(self.files, 1)
        self.conf = ConflictTable()
        self.picks = self.conf.picks
        self.conf.changed.connect(self.count_choices)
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
        self.batch = Picker()
        for key, name in ACTIONS.items():
            self.batch.addItem(name, key)
        tools.addWidget(self.batch)
        assign = button("应用到勾选行")
        assign.clicked.connect(self.assign)
        tools.addWidget(assign)
        self.checked_hint = label("", "small")
        tools.addWidget(self.checked_hint)
        tools.addStretch()
        self.fix = button("仅处理删除")
        self.fix.clicked.connect(self.resolve)
        tools.addWidget(self.fix)
        layout.addWidget(self.conf)
        self.conf_foot = label("", "small")
        self.conf_foot.setWordWrap(True)
        layout.addWidget(self.conf_foot)
        for field, caption in (
            (self.search, "搜索文件名、路径或扩展名"),
            (self.mode, "同步范围"),
            (self.direction, "传输方向"),
            (self.kind, "文件类型"),
            (self.weight, "文件大小"),
            (self.batch, "批量处理方式"),
            (self.files, "待处理的文件和目录"),
        ):
            field.setAccessibleName(caption)
        self.empty_files = EmptyState(self.files, "扫描后可查看待传输的文件", "file")
        self.empty_conf = EmptyState(self.conf, "扫描后可核对冲突和删除", "alert")
        self.empty_repos = EmptyState(self.repos, "当前范围没有 Git 仓库", "branch")
        self.repo_pane = RepositoryPane(self.repos, self.show_log)
        self.records = RecordPane()
        self.info = self.records.view
        for tab, t in zip(
            (self.overview, self.filePane, self.confPane, self.repo_pane, self.records), TABS
        ):
            self.tabs.addTab(tab, t)
        self.bar = FlowBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        v.addWidget(self.bar)
        self.bar.hide()
        self.outcome, feedback = panel("stripe", 8, 10, False)
        self.result_text = label("", "strong")
        self.result_text.setWordWrap(True)
        feedback.addWidget(self.result_text, 1)
        self.retry = button("重试未完成项", "sync", "primary")
        self.retry.clicked.connect(self.retry_failed)
        feedback.addWidget(self.retry)
        see = button("查看详情", "", "link")
        see.clicked.connect(lambda: self.tabs.setCurrentIndex(4))
        feedback.addWidget(see)
        hide = button("完成")
        hide.clicked.connect(self.dismiss_result)
        feedback.addWidget(hide)
        v.addWidget(self.outcome)
        h = QHBoxLayout()
        v.addLayout(h)
        self.status = label("", "small")
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        h.addWidget(self.status, 1)
        self.rate = label("", "small")
        h.addWidget(self.rate)
        self.stop = button("取消同步")
        self.stop.setToolTip("安全停止后续操作。正在写入的文件或仓库将先完成当前步骤。")
        self.stop.clicked.connect(self.stop_transfer)
        self.stop.hide()
        h.addWidget(self.stop)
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
        self.probe = None
        self.uu_job = None
        self.return_channel = route_ui.ReturnChannel()
        self.pulse = QTimer(self)
        self.pulse.setInterval(30000)
        self.pulse.timeout.connect(self.check_connection)
        self.refresh_theme()
        self.restore_layout()
        self.reset()
        self.set_online(None)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "plan"):
            fit_stats(self)

    def dismiss_result(self):
        self.outcome.hide()
        self.retry.hide()
        self.emphasis(self.go.isEnabled())

    def show_log(self, repo):
        self.records.load(self.records.source, repo)
        self.tabs.setCurrentIndex(4)
        self.records.search.setFocus()
        self.records.search.selectAll()

    def review_selection(self):
        if self.busy or not self.plan or not self.files.marked:
            return
        records = self.files.records
        dialog = FileReview(self, self.files)
        try:
            if dialog.exec() and self.files.records is records:
                self.files.select_rows(dialog.excluded, False)
        finally:
            dialog.deleteLater()

    def review_deletes(self):
        for i, key in enumerate(self.conf.keys):
            if self._actions.get(key) == "remove":
                self.tabs.setCurrentIndex(2)
                self.conf.setCurrentCell(i, 0)
                self.conf.scrollToItem(self.conf.item(i, 0), QAbstractItemView.PositionAtCenter)
                self.conf.setFocus()
                return

    def toggle_theme(self):
        self.prefs["dark"] = not self.prefs.get("dark", False)
        self.refresh_theme()
        self.remember()

    def refresh_theme(self):
        dark = self.prefs.get("dark", False)
        previous = None
        if dark != bool(QApplication.instance().property("twDark")) and not self.prefs.get(
            "reduce_motion"
        ):
            previous = Transition.capture(self.centralWidget())
        self.theme_button.setProperty("symbol", "sun" if dark else "moon")
        name = "切换到浅色模式" if dark else "切换到深色模式"
        self.theme_button.setToolTip(name)
        self.theme_button.setAccessibleName(name)
        apply_theme(self, dark)
        if not hasattr(self, "plan"):
            return
        self.set_online(self.online)
        self.overview.display(self.plan, self.states if self.plan else {})
        for i in range(self.repos.rowCount()):
            item = self.repos.item(i, 0)
            item.setForeground(QColor("#" + tone(3 if item.text().strip() == "需处理" else 0)[0]))
        if self.plan:
            self.conf.recolor()
            self.files.recolor()
            self.count_files()
            name = (
                "alert"
                if self.plan["errors"]
                else "sync"
                if (self.files.rowCount() or self.conf.rowCount() or self.needs_git)
                else "check"
            )
            self.flag.setPixmap(
                icon(name, "#" + tone(3 if name == "alert" else 0)[0]).pixmap(20, 20)
            )
        if not self.outcome.isHidden():
            self.color_outcome(self.outcome.property("error"))
        if previous is not None:
            Transition(self.centralWidget(), previous, "mirror", dark)

    def boot(self):
        self.uu_job = route_ui.MappingStart(self)
        if self.uu_job.mapping.auto:
            self.status.setText("正在准备 UU 端口映射…")
            self.uu_job.finished.connect(self.finish_boot)
            self.uu_job.start()
        else:
            self.finish_boot()

    def finish_boot(self):
        if self.uu_job.stop.is_set():
            return
        if self.uu_job.mapping.status and not self.busy:
            self.status.setText(self.uu_job.mapping.status)
        self.pulse.start()
        self.check_connection()
        if (
            "--connect-only" not in sys.argv
            and self.prefs.get("auto", True)
            and not self.busy
            and not self.plan
        ):
            self.preview()

    def check_connection(self):
        if self.busy or (self.probe and self.probe.isRunning()):
            return
        if self.probe:
            self.probe.deleteLater()
        self.probe = route_ui.Check(self, routes.selected(self.prefs))
        self.probe.finished.connect(self.probe_done)
        self.probe.start()

    def probe_done(self):
        job = self.sender()
        if job is not self.probe or job.stop.is_set():
            return
        self.return_channel.update(self.prefs, job.ports)
        if self.busy or not self.pulse.isActive():
            return
        pick = routes.best(job.results)
        ok = pick is not None
        if self.plan and ok != self.plan["online"]:
            self.reset()
            self.summary.setText("设备连接已变化，请重新扫描。")
        self.route = pick.label if pick else ""
        self.set_online(ok)
        if not ok:
            self.badge.setToolTip(" / ".join(r.label for r in job.results) or "请开启 UU 端口映射")

    def set_route(self, value):
        self.route = value
        if self.online:
            self.set_online(True)

    def set_online(self, online):
        self.online = online
        text = "两台在线" if online else "仅本机" if online is False else "正在连接"
        if online is False:
            self.route = ""
        if online and self.route:
            text += "  ·  " + self.route
        self.badge.update_state(online, text, self.activity)
        self.overview.bridge.state(online, self.busy)
        self.badge.setToolTip(
            "台式机 ⇄ 笔记本  ·  " + text + "\n当前线路按 SSH 登录耗时选择。可在设置中测试或切换。"
        )

    def set_activity(self, name):
        self.activity = name
        self.set_online(self.online)

    def remember(self):
        self.prefs.update(
            mode=self.mode.currentIndex(),
            scope=self.selection,
            geometry=bytes(self.saveGeometry().toBase64()).decode(),
            columns={
                name + str(col): view.columnWidth(col)
                for name, view, cols in self.resizable()
                for col in cols
            },
            order=[self.files.sort_col, self.files.reverse],
        )
        try:
            write_prefs(self.prefs)
        except OSError as e:
            self.status.setText("偏好设置未保存 · " + str(e))

    def scope_title(self):
        names = ["桌面散放文件" if k == "." else roots.display(k) for k in self.selection]
        title = (
            names[0] if len(names) == 1 else f"已选 {len(names)} 个目录" if names else "全部目录"
        )
        self.scope.setText(self.scope.fontMetrics().elidedText(title, Qt.ElideMiddle, 164))
        self.scope.setToolTip("\n".join(names) or "选择同步范围，包括普通文件夹的子目录")

    def reset(self):
        self.plan = None
        self.go.setEnabled(False)
        self.conf.clear_plan()
        self._actions = {}
        self._removals = []
        self.unresolved = self.git_count = 0
        self.separate = False
        self.delete_notice.hide()
        self.go.setText("一键同步")
        self.go.setToolTip("")
        self.scan.setText("扫描差异")
        self.fix.hide()
        self.fix.setEnabled(False)
        self.conf_foot.clear()
        self.clear_hidden.hide()
        self.only_matches.hide()
        self.review_files.hide()
        self.overview.bridge.set_verified(False)
        self.retry.hide()
        self.outcome.hide()
        self.fold.hide()
        self.files.clear_plan()
        self.needs_git = self.need_base = False
        self.keys.setEnabled(not self.busy)
        self.private.setVisible(self.keys.isChecked())
        self.repo_pane.lines.clear()
        self.repos.setRowCount(0)
        self.repo_pane.describe()
        for r in c.REPOS:
            if not self.selection or r in self.selection:
                row(self.repos, "待扫描", r, "—", "—", "—")
        self.records.load("")
        self.empty_files.setText("扫描后可查看待传输的文件")
        self.empty_conf.setText("扫描后可核对冲突和删除")
        self.empty_files.show()
        self.empty_conf.show()
        self.empty_repos.setVisible(not self.repos.rowCount())
        self.selection_hint.clear()
        for btn in self.visible_buttons:
            btn.setEnabled(False)
        self.checked_hint.clear()
        self.select_conf.setChecked(False)
        for i, name in enumerate(TABS):
            self.tabs.setTabText(i, name)
        self.summary.setText("扫描后可查看同步方向和文件清单，确认后才会传输或提交。")
        self.status.setText("桌面目录  " + str(c.ROOT))
        self.flag.clear()
        self.summary.setToolTip("")
        self.overview.display()
        self.recent.setText("上次同步  " + self.prefs.get("last", "暂无记录"))
        self.tabs.setCurrentIndex(0)
        self.emphasis(False)

    def emphasis(self, ready):
        for b, on in [(self.scan, not ready), (self.go, ready)]:
            name = "primary" if on and self.retry.isHidden() else ""
            if b.objectName() == name:
                continue
            b.setObjectName(name)
            b.style().unpolish(b)
            b.style().polish(b)
            paint_button(b)

    def settings(self):
        dlg = Settings(self)
        if dlg.exec():
            if self.probe:
                self.probe.cancel()
                self.probe = None
            self.prefs.update(
                link_mode=dlg.links.mode.currentData(),
                uu_return=dlg.links.share.isChecked(),
                uu_auto=dlg.links.auto_uu.isChecked(),
                uu_peer=dlg.links.peer.text().strip(),
                uu_minimize=dlg.links.mini.isChecked(),
            )
            if self.prefs["link_mode"] == routes.TS or not self.prefs["uu_return"]:
                self.return_channel.close()
            self.prefs.update(
                auto=dlg.auto.isChecked(),
                dark=dlg.dark.isChecked(),
                reduce_motion=dlg.reduce.isChecked(),
            )
            self.remember()
            self.refresh_theme()
            self.check_connection()
            self.keys.setChecked(dlg.keys.isChecked())
        dlg.deleteLater()

    def open_qingli(self):
        if self.busy:
            return
        from qingli_ui import QingLiDialog

        self.open_app_dialog(QingLiDialog)

    def open_zhiji(self):
        if self.busy:
            return
        from zhiji_ui import ZhijiDialog

        self.open_app_dialog(ZhijiDialog)

    def open_app_dialog(self, dialog_type):
        active = self.pulse.isActive()
        self.pulse.stop()
        try:
            dialog = dialog_type(self)
            dialog.exec()
            dialog.deleteLater()
        finally:
            if active:
                self.pulse.start()

    def open_manual(self):
        if self.busy:
            return
        from manual_dialog import ManualDialog

        self.pulse.stop()
        try:
            dialog = ManualDialog(self, self.selection)
            dialog.exec()
            if dialog.changed_data:
                self.reset()
                self.summary.setText("手动操作已结束，请重新扫描以更新自动同步清单。")
            dialog.deleteLater()
        finally:
            self.pulse.start()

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
        self.pulse.stop()
        try:
            dlg = Scopes(self)
            if dlg.exec():
                self.selection = sorted(dlg.chosen)
                self.folders = dlg.folders
                self.scope_title()
                self.reset()
                self.remember()
            dlg.deleteLater()
        finally:
            self.pulse.start()

    def logs(self):
        dlg = HistoryDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def start(self, job, callback, refresh=None):
        if self.busy:
            return
        self.report = None
        self.outcome.hide()
        self.started = time.monotonic()
        self.stop.setVisible(refresh is not None)
        self.stop.setEnabled(True)
        self.stop.setText("取消同步")
        self.busy = True
        self.retry.hide()
        self.delete_notice.setEnabled(False)
        fit_stats(self)
        self.set_activity("扫描差异中" if refresh is None else "正在同步")
        self.bar.show()
        self.bar.setRange(0, 0)
        self.go.setEnabled(False)
        for b in (
            self.keys,
            self.mode,
            self.scan,
            self.scope,
            self.config,
            self.theme_button,
            self.vault,
            self.qingli,
            self.zhiji,
            self.codex,
            self.switch,
            self.manual_btn,
            self.filePane,
            self.confPane,
        ):
            b.setEnabled(False)
        self.summary.setToolTip("")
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
        prefix = "自动复查 · " if self.report is not None else ""
        self.status.setText(
            self.status.fontMetrics().elidedText(
                prefix + msg, Qt.ElideMiddle, max(180, self.status.width())
            )
        )
        self.status.setToolTip(msg)
        if (
            self.report is None
            and self.task.refresh is not None
            and not self.task.cancel_event.is_set()
        ):
            if msg.startswith("传输 "):
                self.summary.setText(msg.rpartition(" · ")[0] or msg)
                self.summary.setToolTip(msg)
            else:
                self.summary.setText("正在执行已确认的操作…")
                self.summary.setToolTip("")

    def transfer_progress(self, values):
        current, total, speed = values
        if not total:
            return
        self.bar.setRange(0, 1000)
        progress_units = max(0, min(1000, int(1000 * current / total)))
        self.bar.setValue(progress_units)
        percent = f"{progress_units // 10}%"
        if self.report is None and not self.task.cancel_event.is_set():
            progress = f"正在传输   {percent}"
            if progress != self.activity:
                self.set_activity(progress)
        seconds = max(0, int((total - current) / speed)) if speed else 0
        left = f"   ·   预计 {seconds // 60} 分 {seconds % 60} 秒" if speed else ""
        self.rate.setText(
            f"{percent}    {size(current)} / {size(total)}   ·   {size(speed)}/s" + left
        )

    def action_result(self, report):
        self.report = report
        self.set_activity("正在复查")
        self.stop.hide()
        self.elapsed = time.monotonic() - self.started
        result, failed = report
        self.bar.setRange(0, 0)
        self.rate.clear()
        self.counts = getattr(self.task, "counts", {})
        short = report_text(self.counts, result, failed)
        self.summary.setText(short + "   ·   正在复查…")
        self.records.load("\n".join(result + ["未完成 · " + x for x in failed]))
        if failed:
            self.tabs.setCurrentIndex(4)
        self.status.setText("正在核对两端最新状态…")

    def done(self, result):
        self.task.wait()
        self.busy = False
        self.delete_notice.setEnabled(True)
        self.set_activity("")
        self.bar.hide()
        self.stop.hide()
        self.rate.clear()
        for b in (
            self.keys,
            self.mode,
            self.scan,
            self.scope,
            self.config,
            self.theme_button,
            self.vault,
            self.qingli,
            self.zhiji,
            self.codex,
            self.switch,
            self.manual_btn,
            self.filePane,
            self.confPane,
        ):
            b.setEnabled(True)
        if not result[0]:
            if self.online is None:
                self.badge.update_state(False, "检查未完成")
                self.overview.bridge.state(False)
            if self.report is not None:
                details = self.records.source
                self.reset()
                self.summary.setText(
                    report_text(self.counts, *self.report) + "   ·   当前差异尚未确认"
                )
                self.records.load(details + "\n自动刷新失败 · " + result[1])
                self.status.setText("自动刷新失败，请重新核对后再继续。")
                self.tabs.setCurrentIndex(4)
                self.scan.setText("重新核对")
            else:
                self.reset()
                self.status.setText("操作未完成，请重新扫描")
                QMessageBox.warning(self, "操作未完成", result[1])
            return
        self.callback(result[1])

    def preview(self):
        if self.busy:
            return
        self.capture_checks()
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
        saved = self.carry
        self.carry = None
        if saved and saved[:2] != (p.get("mode"), p.get("selected")):
            saved = None
        self.plan = p
        self.folders = p["folders"]
        self.states = {}
        self.checked_at = time.strftime("%H:%M:%S")
        self.outcome.hide()
        self.retry.hide()
        self.known_dirs = sorted(set(self.known_dirs) | set(p.get("tree", [])))
        self.set_online(p["online"])
        self.repo_pane.lines.clear()
        self.repos.setRowCount(0)
        self.repo_pane.describe()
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
            self.keynames.extend(
                f"{LABEL[side]} · {r}/{key}"
                for side, x in pair.items()
                for key in x.get("keys", {})
            )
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
            shown = "与远端一致" if tag == "已对齐" and not p["online"] else tag
            changes = repo_changes(r, pair)
            self.repo_pane.lines[r] = [f"{r} · {shown} · 远端 main {ref[:7] or '未核实'}", *changes]
            lines.extend(self.repo_pane.lines[r])
            row(
                self.repos,
                shown,
                r,
                git_label(pair.get("desktop")),
                git_label(pair.get("laptop")),
                ref[:7] or "—",
            )
        if self.states:
            focus = next((i for i, tag in enumerate(self.states.values()) if tag != "已对齐"), 0)
            self.repos.setCurrentCell(focus, 1)
        self.git_count = sum(x not in ("已对齐", "需处理") for x in self.states.values())
        self.needs_git = bool(self.git_count)
        self.need_base = any(p.get("base", {}).get(k) != v for k, v in p["equal"].items())
        n = len(p["ops"]) + len(p["dirs"]) + len(p.get("moves", ()))
        group = self.prefs.get("grouped", n >= GROUP_LIMIT)
        self.group.setChecked(group)
        self.files.load(p, group, saved[2] if saved else None)
        self.fold.setVisible(bool(group and n))
        self.fold.setText(
            "展开全部"
            if self.files.groups and set(self.files.groups) <= self.files.collapsed
            else "收起全部"
        )
        if saved:
            with QSignalBlocker(self.search):
                self.search.setText(saved[4])
            for b, idx in zip((self.direction, self.kind, self.weight), saved[3]):
                with QSignalBlocker(b):
                    b.setCurrentIndex(idx)
        self.files.blockSignals(False)
        self.files.setUpdatesEnabled(True)
        self.conf.load(p, saved[6] if saved else ())
        self.count_choices(recount=False)
        self.records.load("\n".join(lines) or "没有待处理的 Git 修改或扫描提示。")
        for i, n in ((1, len(self.files.rows)), (2, self.conf.rowCount()), (3, len(p["git"]))):
            self.tabs.setTabText(i, f"{TABS[i]}  {n}")
        self.empty_repos.setVisible(not self.repos.rowCount())
        self.empty_conf.setVisible(not self.conf.rowCount())
        self.empty_conf.setText("本次没有列出冲突或删除")
        self.overview.display(p, self.states)
        self.filter_files()
        self.scan.setText("重新扫描" if not p["online"] else "扫描差异")
        self.status.setText(f"扫描完成   ·   {self.checked_at}   ·   未执行同步")
        clean = self.aligned(p)
        self.overview.bridge.set_verified(clean and p["mode"] != "git" and "base" in p)
        name = "alert" if p["errors"] or not p["online"] else "check" if clean else "sync"
        self.flag.setPixmap(icon(name, "#" + tone(3 if name == "alert" else 0)[0]).pixmap(20, 20))
        self.tabs.setCurrentIndex(
            1
            if self.files.rowCount()
            else 2
            if self.conf.rowCount()
            else 3
            if self.needs_git or (not p["online"] and self.states)
            else 4
            if p["errors"]
            else 0
        )
        if saved:
            self.files.verticalScrollBar().setValue(saved[5])

    def filter_files(self):
        if self.files.signalsBlocked():
            return
        filters = (
            self.search.text().casefold().strip(),
            self.direction.currentIndex(),
            self.kind.currentIndex(),
            self.weight.currentIndex(),
        )
        self.fold.setEnabled(not any(filters))
        if filters != self.files.filters:
            self.files.apply_filter(*filters)
        else:
            self.count_files()
        self.empty_files.setVisible(
            not self.files.visible and (any(filters) or not self.files.groups)
        )
        self.empty_files.setText(
            "没有匹配的文件，试试清除筛选" if self.files.rowCount() else "本次没有列出待传输的文件"
        )

    def tick_visible(self, on):
        self.files.select_rows(self.files.visible, on)

    def checked(self):
        return self.files.checked()

    def aligned(self, p):
        return (
            p["online"]
            and not p["errors"]
            and not self.difference_count()
            and (p["mode"] != "git" or bool(self.states))
        )

    def difference_count(self):
        return (
            len(self.files.rows)
            + self.conf.rowCount()
            + sum(tag != "已对齐" for tag in self.states.values())
        )

    def count_files(self, *_):
        p = self.plan
        if not p:
            return
        totals = self.files.totals
        marked = len(self.files.marked)
        visible = len(self.files.visible)
        hidden = self.files.hidden_count
        filtering = any(self.files.filters)
        hint = f"已选 {marked:,} / {len(self.files.rows):,} 项"
        if filtering or hidden:
            hint += f"   ·   可见已选 {marked - hidden:,}"
        if hidden:
            hint += (
                f"   ·   {hidden:,} 项被筛选隐藏" if filtering else f"   ·   折叠已选 {hidden:,} 项"
            )
        self.selection_hint.setText(hint)
        self.selection_hint.setToolTip("隐藏和折叠的勾选仍保留，点击「查看已选」逐项核对。")
        self.review_files.setVisible(bool(marked))
        self.clear_hidden.setVisible(bool(hidden))
        self.clear_hidden.setEnabled(bool(visible))
        self.only_matches.setVisible(filtering and bool(visible))
        self.only_matches.setEnabled(bool(hidden or marked < visible))
        for btn in self.visible_buttons:
            btn.setEnabled(bool(visible))
        if self.files.grouped:
            self.fold.setText(
                "展开全部"
                if len(self.files.groups) == len(self.files.collapsed)
                and self.files.groups.keys() <= self.files.collapsed
                else "收起全部"
            )
        self.overview.update_files(p, totals, self.unresolved)
        summary = totals.labels()
        if self.needs_git:
            summary.append(f"Git {self.git_count} 个仓库")
        if self.unresolved:
            summary.append(f"待决定 {self.unresolved:,}")
        if self.separate:
            summary.insert(0, f"本次仅处理冲突与删除 {len(self._actions):,} 项")
            summary = [summary[0], "其余项目留到复查后"]
        if not p["online"]:
            text = LABEL[c.OTHER] + "离线"
            if self.states:
                text += "   ·   仅核对本机 Git 和远端 main"
                if self.needs_git:
                    text += f"   ·   待同步 {self.git_count} 个仓库"
            else:
                text += "   ·   连接后请重新扫描"
            summary = [text]
        elif self.aligned(p):
            scope = {"git": "所选仓库", "files": "所选文件"}.get(p["mode"], "所选范围")
            summary = [f"{scope}已对齐", self.checked_at]
            if p["mode"] != "git":
                summary.append(f"文件一致 {len(p['equal']):,} 个")
            if self.states:
                summary.append(f"已核对 {len(self.states)} 个仓库")
            if self.need_base:
                summary.append("可保存初始同步记录")
        elif not summary:
            summary = ["仅处理已选删除项" if self._removals else "未勾选待传输文件"]
        if p["errors"]:
            summary.append(f"{len(p['errors'])} 条提示，见详细记录")
        self.summary.setText("    ·    ".join(summary))
        self.summary.setToolTip("\n".join(p["errors"]))
        self.delete_notice.setVisible(bool(self.delete_count))
        self.delete_notice.setText(f"永久删除 {self.delete_count:,}")
        ready = bool(marked or self._actions or self.needs_git or self.need_base)
        blocked = (
            not self.separate and p["errors"] and (self._removals or totals.moves or totals.edited)
        )
        caption = (
            f"先处理 {len(self._actions):,} 项"
            if self.separate
            else "同步本机 Git"
            if not p["online"] and self.states
            else "保存同步记录"
            if self.need_base and not (marked or self._removals or self.needs_git)
            else "一键同步"
        )
        self.go.setEnabled(ready and not blocked and not self.busy)
        self.go.setText(caption)
        self.go.setToolTip(
            "扫描提示尚未解决，已暂停移动和删除，请先重新扫描。"
            if blocked
            else "仅处理已指定的冲突和删除，随后自动复查。"
            if self.separate
            else f"已选操作 {marked:,} 项，含隐藏 {hidden:,} 项。Git {self.git_count} 个，永久删除 {self.delete_count} 项。"
        )
        self.emphasis(self.go.isEnabled())

    def chosen_deletions(self):
        return list(self._removals)

    def selected_plan(self, items=None, removals=None):
        chosen = {x[0] for _, x in (self.checked() if items is None else items)}
        p = self.plan
        return dict(
            p,
            ops=[x for x in p["ops"] if x[0] in chosen],
            dirs=[x for x in p["dirs"] if x[0] in chosen],
            moves=[x for x in p.get("moves", ()) if x[1] in chosen],
            removals=self.chosen_deletions() if removals is None else removals,
        )

    def choices(self):
        return dict(self._actions)

    def count_choices(self, *_, recount=True):
        self._checked, self._actions = self.conf.selection()
        self._removals = [
            key for key in self.plan.get("removals", ()) if self._actions.get(key) == "remove"
        ]
        n, total = len(self._actions), len(self.conf.keys)
        self.unresolved = total - n
        self.delete_count = sum(value == "remove" for value in self._actions.values())
        self.separate = n > len(self._removals)
        self.select_conf.setChecked(bool(total) and len(self._checked) == total)
        skipped = len(self._checked) - n
        hint = f"已勾选 {len(self._checked):,} 项" + (
            f"   ·   其中跳过 {skipped:,}" if skipped else ""
        )
        self.checked_hint.setText(hint if total else "")
        self.fix.setText(f"仅处理删除（{n}）")
        self.fix.setVisible(bool(n) and not self.separate)
        self.fix.setEnabled(bool(n))
        if total:
            hint = (
                f"永久删除 {self.delete_count:,}   ·   其他处理 {n - self.delete_count:,}"
                f"   ·   未处理 {self.unresolved:,}"
            )
            note = (
                "点击上方「先处理」核对本次清单。"
                if self.separate
                else "勾选的删除项随一键同步执行，可取消勾选或改为恢复文件。"
                if self.delete_count
                else "选择处理方式后，再确认执行。"
            )
            self.conf_foot.setText(hint + "     " + note)
        else:
            self.conf_foot.clear()
        if recount and self.plan and not self.files.signalsBlocked():
            self.count_files()

    def check_conflicts(self, checked):
        self.conf.tick_all(checked)

    def assign(self):
        if not self._checked:
            QMessageBox.information(self, "选择文件", "先勾选要批量设置的行。")
            return
        for i in self._checked:
            self.conf.choose(i, self.batch.currentData(), notify=False)
        self.count_choices()

    def resolve(self, _checked=False, *, retry=None):
        p = self.plan
        actions = self.choices() if retry is None else retry
        if self.busy or not p or not actions:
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
        stats = f"处理 {len(actions) - len(deletes)} 项   ·   永久删除 {len(deletes)} 项。"
        stats += "\n覆盖或删除后无法撤销。本次不处理普通文件清单和 Git，完成后自动复查。"
        if "both" in actions.values():
            stats += "\n保留两份时，原名采用台式机版本，笔记本版本另存为副本。"
        if "latest" in actions.values():
            stats += "\n已按修改时间逐项判断，展开详情可查看传输方向。"
        if (
            confirm_sync(
                self,
                "确认处理冲突与删除",
                f"处理所选的 {len(actions)} 个文件？",
                stats,
                lines,
                deletes,
            )
            and p is self.plan
        ):
            self.run_action(p, lambda s: s.resolve(p, actions), False, actions)

    def apply(self):
        if self.busy or not self.plan or not self.go.isEnabled():
            return
        if self.separate:
            self.resolve()
            return
        original = self.plan
        p = self.selected_plan()
        totals = self.files.totals
        lines = []
        if not p["online"]:
            lines.append("另一台电脑未连接，本次只处理本机 Git。")
        if self.needs_git:
            lines.append(
                f"Git   ·   {self.git_count} 个仓库按预览同步 main。公开仓库的推送会公开可见。"
            )
        if self.files.marked:
            lines.append("文件   ·   " + "   ·   ".join(totals.labels()))
            hidden = self.files.hidden_count
            if hidden:
                lines.append(f"其中 {hidden:,} 项已勾选，当前被筛选隐藏或折叠。")
            if totals.edited:
                lines.append("改名或移动并更新时，校验新版后移除旧路径。")
            if totals.sent.total():
                lines.append(
                    f"传输 {totals.sent.total():,} 个文件，共 {size(totals.sizes.total())}。覆盖不留备份。"
                )
        if self.unresolved:
            lines.append(f"暂时跳过 {self.unresolved:,} 项冲突或单边删除。")
        if self.need_base:
            lines.append("记录内容一致的文件，供以后判断修改和删除。")
        if self.keynames:
            lines.extend(["以下敏感文件会进入私有仓库历史", *self.keynames])
        deletes = fc.deletion_list(p, p["removals"])
        details = [fc.describe(p, *move) for move in p["moves"]]
        for key, side in p["ops"]:
            action = "覆盖" if key in p["files"][fc.PEER[side]] else "新增"
            details.append(f"{action} · {LABEL[side]} → {LABEL[fc.PEER[side]]} · {key}")
        details.extend(f"新建目录 · {LABEL[dst]} · {key}" for key, dst in p["dirs"])
        for repo, tag in self.states.items():
            if tag != "已对齐":
                details.extend(self.repo_pane.lines[repo])
        if (
            confirm_sync(
                self, "确认本次同步", "现在执行所选操作？", "\n".join(lines), details, deletes
            )
            and original is self.plan
        ):
            self.run_action(p, lambda s: s.apply(p, True), True)

    def run_action(self, plan, job, fetch_remote, actions=None):
        self.capture_checks()
        self.attempt = plan
        self.attempt_actions = actions
        args = (plan["mode"], list(plan["selected"]), self.keys.isChecked(), fetch_remote)
        self.start(job, self.finished, args)

    def finished(self, p):
        result, failed = self.report
        self.last_plan, self.last_actions = self.attempt, self.attempt_actions
        self.display(p)
        details = self.records.source
        report = "操作结果\n" + "\n".join(result + ["未完成 · " + x for x in failed])
        self.records.load(report + "\n\n复查记录\n" + details)
        error = bool(failed or p["errors"])
        stopped = self.task.cancel_event.is_set() and bool(failed)
        duration = (
            f"{self.elapsed:.1f} 秒"
            if self.elapsed < 60
            else f"{int(self.elapsed // 60)} 分 {int(self.elapsed % 60)} 秒"
        )
        short = report_text(self.counts, result, failed)
        if error:
            self.overview.bridge.set_verified(False)
            self.tabs.setCurrentIndex(4)
            self.status.setText(f"复查结束   ·   {self.checked_at}   ·   请核对下方结果和详细记录")
            self.summary.setText(
                "同步已停止，已完成的操作保留。"
                if stopped
                else "有项目未完成或未能核实，已保留本次记录。"
            )
            todo = self.remaining()
            can_retry = bool(todo) and (
                self.last_actions
                or not any(
                    x.get("keys") for pair in todo.get("git", {}).values() for x in pair.values()
                )
            )
            if can_retry:
                n = len(todo) if self.last_actions else count_plan(todo)
                self.retry.setText(f"重试 {n:,} 项")
                self.retry.setToolTip("仅重试复查后方向、内容和版本仍相同的原选项。")
            else:
                self.retry.setText("重新核对")
                self.retry.setToolTip("扫描最新状态，重新核对后再操作。")
            self.retry.setProperty("recheck", not bool(can_retry))
            self.retry.show()
            self.emphasis(False)
            text = ("已取消   ·   " if stopped else "") + short
            if p["errors"]:
                text += f"   ·   {len(p['errors'])} 条复查提示"
            elif not can_retry:
                text += "   ·   原选项已变化，请重新核对"
        else:
            self.prefs["last"] = time.strftime("%m-%d %H:%M")
            self.remember()
            self.recent.setText("上次同步  " + self.prefs["last"])
            self.status.setText(
                "已自动复查   ·   "
                + ("所选范围已对齐" if self.aligned(p) else "仅显示剩余差异")
                + "   ·   结果见详细记录"
            )
            self.retry.hide()
            text = f"{short}    ·    剩余差异 {self.difference_count():,}    ·    {duration}"
        self.result_text.setText(text)
        self.result_text.setToolTip(report[:1600])
        self.color_outcome(error)
        self.outcome.show()
        if not error and self.aligned(p):
            dissolve(self.badge)

    def color_outcome(self, error):
        self.outcome.setProperty("error", error)
        fg, bg = tone(3 if error else 0)
        self.outcome.setStyleSheet(f"QFrame#stripe{{background:#{bg};border-radius:9px}}")
        self.result_text.setStyleSheet("color:#" + fg)

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
            self.status.setText("正在处理，请完成后再关闭。")
        else:
            if self.isVisible() and "--test" not in sys.argv:
                self.remember()
            self.pulse.stop()
            if self.probe:
                self.probe.cancel()
            self.return_channel.close()
            if self.uu_job:
                self.hide()
                self.uu_job.close()
            event.accept()

    def retry_failed(self):
        if self.busy:
            return
        if self.retry.property("recheck"):
            self.preview()
            return
        todo = self.remaining()
        if not todo:
            return
        if self.last_actions:
            self.resolve(retry=todo)
            return
        details = [fc.describe(todo, *m) for m in todo["moves"]]
        details.extend(LABEL[s] + " 发出 · " + k for k, s in todo["ops"])
        details.extend("新建目录 · " + k for k, _ in todo["dirs"])
        details.extend("Git · " + repo for repo in todo["git"])
        n = sum(todo["files"][s][k][1] for k, s in fc.transfers(todo))
        message = f"只处理复查后仍匹配的原选项，共传输 {size(n)}。覆盖不留备份。"
        if todo["git"]:
            message += " 本次包含 Git 提交或推送。"
        if any(x.get("keys") for pair in todo["git"].values() for x in pair.values()):
            QMessageBox.information(self, "请重新核对", "涉及私有库密钥，请重新扫描并逐项确认。")
            return
        if confirm_sync(
            self,
            "重试未完成项",
            "确认重试？",
            message,
            details,
            fc.deletion_list(todo, todo["removals"]),
        ):
            self.run_action(todo, lambda session: session.apply(todo, True), True)

    def remaining(self):
        if not self.last_plan or not self.plan or self.plan["errors"]:
            return None
        if self.last_actions:
            pending = set(self.plan["conf"]) | set(self.plan["deleted"])
            return {
                k: v
                for k, v in self.last_actions.items()
                if k in pending
                and all(
                    self.plan["files"][s].get(k) == self.last_plan["files"][s].get(k) for s in LABEL
                )
            }
        todo = fc.retry_plan(self.last_plan, self.plan)
        return (
            todo if any(todo.get(k) for k in ("ops", "dirs", "moves", "removals", "git")) else None
        )

    def capture_checks(self):
        if not self.plan:
            return
        p = self.plan
        proposed = set(p.get("removals", ()))
        self.carry = (
            p.get("mode"),
            p.get("selected"),
            self.files.checks(),
            [b.currentIndex() for b in (self.direction, self.kind, self.weight)],
            self.search.text(),
            self.files.verticalScrollBar().value(),
            {
                k
                for i, k in enumerate(self.picks)
                if k in proposed and self.conf.item(i, 0).checkState() != Qt.Checked
            },
        )

    def stop_transfer(self):
        if not self.busy or self.report is not None:
            return
        self.task.cancel_event.set()
        self.stop.setEnabled(False)
        self.stop.setText("正在停止…")
        self.set_activity("正在安全停止")
        self.summary.setText("正在安全停止，已完成的操作将保留。")

    def fold_all(self):
        self.files.toggle_all()
        self.fold.setText(
            "展开全部" if set(self.files.groups) <= self.files.collapsed else "收起全部"
        )

    def regroup(self, on):
        self.prefs["grouped"] = on
        self.files.grouped = on
        self.files.rebuild()
        self.fold.setVisible(on and bool(self.files.groups))
        self.fold.setText(
            "展开全部"
            if self.files.groups and set(self.files.groups) <= self.files.collapsed
            else "收起全部"
        )

    def focus_search(self):
        if self.busy:
            return
        if self.tabs.currentIndex() == 4:
            self.records.search.setFocus()
            self.records.search.selectAll()
            return
        self.tabs.setCurrentIndex(1)
        self.search.setFocus()
        self.search.selectAll()

    def resizable(self):
        return [("files", self.files, (0, 2, 3)), ("conf", self.conf, (4,))]

    def restore_layout(self):
        geometry = self.prefs.get("geometry")
        if isinstance(geometry, str):
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode()))
        cols = self.prefs.get("columns", {})
        for name, view, indexes in self.resizable():
            view.setWordWrap(False)
            for col in indexes:
                w = cols.get(name + str(col)) if isinstance(cols, dict) else None
                if isinstance(w, int) and 78 <= w <= 390:
                    view.setColumnWidth(col, w)
        order = self.prefs.get("order")
        if isinstance(order, list) and len(order) == 2 and order[0] in range(4):
            self.files.sort_col, self.files.reverse = order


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
    if not {"--connect-only", "--test", "--preview"}.intersection(sys.argv):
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
