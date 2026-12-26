"""UI for read-only route checks and the optional loopback return connection."""

import subprocess
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

import core as c
import routes
import uu_mapping
from appearance import Picker, button, label


class MappingStart(QThread):
    def __init__(self, win):
        super().__init__(win)
        self.mapping = uu_mapping.Mapping(win.prefs)
        self.stop = threading.Event()

    def run(self):
        self.mapping.open(self.stop)

    def close(self):
        self.stop.set()
        self.wait()
        self.mapping.close()


class Check(QThread):
    sample = Signal(object)

    def __init__(self, parent, mode, full=False):
        super().__init__(parent)
        self.mode = mode
        self.full = full
        self.stop = threading.Event()
        self.ports = set()
        self.results = []

    def run(self):
        self.ports = routes.listeners() if self.mode != routes.TS else set()
        paths = routes.candidates(self.mode, self.ports)
        if self.full and not self.ports:
            self.sample.emit(routes.Result(routes.UU, error="未开启映射"))
        self.results = routes.race(paths, full=self.full, stop=self.stop, callback=self.sample.emit)
        if (
            not self.full
            and not self.stop.is_set()
            and routes.retryable(self.results)
            and not routes.best(self.results)
        ):
            self.results = routes.race(paths, retry=True, stop=self.stop)

    def cancel(self):
        self.stop.set()
        self.wait()


class ReturnChannel:
    """One GUI-owned SSH process, stopped when the GUI exits or sharing is disabled."""

    def __init__(self):
        self.process = None

    def close(self):
        process, self.process = self.process, None
        if process and process.poll() is None:
            process.kill()
            process.wait()

    def update(self, prefs, ports):
        if not (
            prefs.get("uu_return", routes.SHARE_DEFAULT)
            and routes.selected(prefs) != routes.TS
            and routes.UU in ports
        ):
            self.close()
            return
        if self.process and self.process.poll() is None:
            return
        try:
            self.process = subprocess.Popen(
                routes.ssh_args(routes.UU, 10, share=True),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=c.FLAGS,
            )
        except (ValueError, OSError, subprocess.SubprocessError):
            self.process = None


class LinkSettings(QWidget):
    def __init__(self, win):
        super().__init__()
        self.job = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        top = QHBoxLayout()
        top.addWidget(label("连接线路", "strong"))
        self.mode = Picker()
        for key, name in routes.MODES.items():
            self.mode.addItem(name, key)
        self.mode.setCurrentIndex(self.mode.findData(routes.selected(win.prefs)))
        top.addWidget(self.mode, 1)
        self.run_test = button("测试线路", "scan")
        self.run_test.clicked.connect(self.test)
        top.addWidget(self.run_test)
        layout.addLayout(top)
        self.tip = label("自动择优会同时尝试 SSH 登录，先连通并核对身份的线路优先。", "small")
        self.tip.setWordWrap(True)
        layout.addWidget(self.tip)
        row = QHBoxLayout()
        self.scores = {}
        for path in (routes.UU, routes.TS):
            score = label(routes.LABELS[path] + " · 未测试", "route")
            score.setMinimumHeight(26)
            score.setMaximumHeight(70)
            score.setTextFormat(Qt.PlainText)
            score.setWordWrap(True)
            row.addWidget(score, 1)
            self.scores[path] = score
        layout.addLayout(row)
        self.share = QCheckBox("允许对端通过 UU 连回本机")
        self.share.setChecked(bool(win.prefs.get("uu_return", routes.SHARE_DEFAULT)))
        layout.addWidget(self.share)
        self.auto_uu = QCheckBox("启动时自动开启 UU 映射，退出时自动关闭")
        self.auto_uu.setChecked(bool(win.prefs.get("uu_auto", routes.UU_AUTO_DEFAULT)))
        layout.addWidget(self.auto_uu)
        options = QHBoxLayout()
        options.addWidget(label("UU 对端名称", "small"))
        self.peer = QLineEdit(uu_mapping.peer_name(win.prefs))
        self.peer.setPlaceholderText("填写 UU 中的设备名")
        self.peer.setMaxLength(100)
        options.addWidget(self.peer, 1)
        self.mini = QCheckBox("自动最小化映射窗口")
        self.mini.setChecked(bool(win.prefs.get("uu_minimize", True)))
        options.addWidget(self.mini)
        layout.addLayout(options)
        self.auto_uu.toggled.connect(self.changed)
        info = label(
            "下次启动生效。空列表会新建 TwinSync 规则。已有映射或含其他规则的窗口将保留。",
            "small",
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        if getattr(win, "uu_job", None) and win.uu_job.mapping.status:
            layout.addWidget(label(win.uu_job.mapping.status, "small"))
        self.mode.currentIndexChanged.connect(self.changed)
        self.changed()

    def changed(self):
        allowed = self.mode.currentData() != routes.TS
        self.share.setEnabled(allowed)
        self.auto_uu.setEnabled(allowed)
        self.mini.setEnabled(allowed and self.auto_uu.isChecked())
        self.peer.setEnabled(allowed and self.auto_uu.isChecked())

    def test(self):
        if self.job and self.job.isRunning():
            return
        if self.job:
            self.job.deleteLater()
        self.run_test.setEnabled(False)
        for path, score in self.scores.items():
            score.setText(routes.LABELS[path] + " · 测试中…")
        self.tip.setText("仅测试 SSH 登录和主机名，不读取文件或聊天。")
        self.job = Check(self, "auto", True)
        self.job.sample.connect(self.sample)
        self.job.finished.connect(self.done)
        self.job.start()

    def sample(self, result):
        path = routes.TS if result.path == routes.TS else routes.UU
        self.scores[path].setText(result.label)

    def done(self):
        self.run_test.setEnabled(True)
        pick = routes.best(self.job.results)
        if pick:
            self.sample(pick)
            self.tip.setText("本次最快 · " + pick.label + "  （含 SSH 登录和主机名核对）")
        else:
            self.tip.setText(routes.guidance(self.job.results))

    def cancel(self):
        if self.job and self.job.isRunning():
            self.job.cancel()
