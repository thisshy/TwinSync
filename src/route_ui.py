"""UI for read-only route checks and the optional loopback return connection."""

import subprocess
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QVBoxLayout, QWidget

import core as c
import routes
from appearance import Picker, button, label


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
        if not self.full and not self.stop.is_set() and paths and not routes.best(self.results):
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
            score = label(routes.LABELS[path] + " · 未测试", "strong")
            score.setTextFormat(Qt.PlainText)
            score.setWordWrap(True)
            row.addWidget(score, 1)
            self.scores[path] = score
        layout.addLayout(row)
        self.share = QCheckBox("允许对端通过 UU 连回本机")
        self.share.setChecked(bool(win.prefs.get("uu_return", routes.SHARE_DEFAULT)))
        layout.addWidget(self.share)
        info = label(
            "UU 映射需保持开启（本机 22222 → 对端 22）。双向连接还需保持本机 TwinSync 运行，并允许 SSH 在对端回环地址监听 22223。",
            "small",
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        self.mode.currentIndexChanged.connect(self.changed)
        self.changed()

    def changed(self):
        self.share.setEnabled(self.mode.currentData() != routes.TS)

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
            self.tip.setText("两条线路均未通过 SSH 验证，请检查设备和端口映射。")

    def cancel(self):
        if self.job and self.job.isRunning():
            self.job.cancel()
