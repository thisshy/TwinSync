from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

import core as c
import file_changes as fc
from appearance import button, label, mark, panel, tone
from sync import size


def build_stats(win, layout):
    h = QHBoxLayout()
    h.setSpacing(14)
    layout.addLayout(h)
    win.metrics = []
    for n, (caption, symbol, target) in enumerate(
        [
            ("待传输文件", "file", 1),
            ("传输大小", "storage", 1),
            ("Git 待处理", "branch", 3),
            ("冲突与删除", "alert", 2),
        ]
    ):
        box, row = panel("card", 10, 11, False)
        row.addWidget(mark(symbol, n, 34, 19))
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(label(caption, "small"))
        val = label("—", "num")
        win.metrics.append(val)
        col.addWidget(val)
        row.addLayout(col)
        row.addStretch()
        h.addWidget(box, 1)
        box.setCursor(Qt.PointingHandCursor)
        box.mousePressEvent = lambda event, t=target: win.tabs.setCurrentIndex(t)


class Overview(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 12, 0, 0)
        outer.setSpacing(14)
        self.directions = []
        self.repo_rows = []
        for index, title, tab in [(0, "文件传输", 1), (1, "Git 仓库", 3)]:
            box, v = panel(pad=19, gap=10)
            outer.addWidget(box, 1)
            head = QHBoxLayout()
            v.addLayout(head)
            head.addWidget(label(title, "h"))
            head.addStretch()
            jump = button("查看文件  ›" if not index else "查看仓库  ›", "", "link")
            jump.clicked.connect(lambda _, t=tab: win.tabs.setCurrentIndex(t))
            head.addWidget(jump)
            if index == 0:
                for i, side in enumerate(["desktop", "laptop"]):
                    strip, row = panel("stripe", 13, 12, False)
                    row.addWidget(mark(["forward", "back"][i], i, 34, 18))
                    row.addWidget(label(["台式机  →  笔记本", "笔记本  →  台式机"][i], "strong"))
                    row.addStretch()
                    count = label("—", "strong")
                    row.addWidget(count)
                    self.directions.append((side, count))
                    v.addWidget(strip)
                self.tip = label("", "sub")
                self.tip.setWordWrap(True)
                v.addStretch()
                v.addWidget(self.tip)
            else:
                for name in c.REPOS:
                    strip, row = panel("stripe", 9, 10, False)
                    row.addWidget(mark("branch", 2, 27, 16))
                    row.addWidget(label(name, "strong"))
                    row.addStretch()
                    status = label("待扫描", "small")
                    row.addWidget(status)
                    self.repo_rows.append((name, status))
                    v.addWidget(strip)
                self.git_note = label("", "sub")
                v.addStretch()
                v.addWidget(self.git_note)

    def display(self, p=None, states=None):
        states = states or {}
        git = sum(tag != "已对齐" for tag in states.values())
        entries = [] if not p else fc.transfers(p)
        scanned = (
            p
            and p["mode"] != "git"
            and p["online"]
            and "base" in p
            and not any("暂停本次文件复制" in err for err in p["errors"])
        )
        total = 0
        for side, count in self.directions:
            matches = [k for k, s in entries if s == side]
            val = sum(p["files"][side][k][1] for k in matches)
            total += val
            count.setText(
                (str(len(matches)) + " 个   ·   " + size(val) if matches else "0 个")
                if scanned
                else "—"
            )
        for name, lab in self.repo_rows:
            state = states.get(name, "未选中" if p else "待扫描")
            i = 0 if state == "已对齐" else 3 if state == "需处理" else 1 if name in states else 4
            fg, bg = tone(i)
            lab.setText(state)
            lab.setStyleSheet(f"color:#{fg};background:#{bg};border-radius:6px;padding:4px 10px")
        if not p:
            self.tip.setText("扫描后显示两个方向的文件数和大小。")
            self.git_note.setText("扫描将核对远端 main 分支。")
        else:
            self.tip.setText(
                f"内容一致 {len(p['equal']):,} 个    ·    待建目录 {len(p['dirs'])} 个"
                if scanned
                else ("当前仅检查 Git 仓库。" if p["mode"] == "git" else "本次未完成双机文件比对。")
            )
            self.git_note.setText(
                f"已检查 {len(states)} 个仓库    ·    {git} 个待处理"
                if states
                else "本次范围不含 Git 仓库。"
            )
        if p and p.get("moves"):
            self.tip.setText(self.tip.text() + f"    ·    改名或移动 {len(p['moves'])} 项")
        vals = [
            f"{len(entries):,}" if scanned else "—",
            size(total) if scanned else "—",
            str(git) if states else "—",
            str(len(p["conf"]) + len(p["deleted"])) if scanned else "—",
        ]
        for lab, val in zip(self.win.metrics, vals):
            lab.setText(val)
