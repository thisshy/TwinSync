from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

import core as c
import file_changes as fc
from appearance import button, label, mark, panel, tone
from sync import size
from visuals import Bridge


def build_stats(win, layout):
    h = QHBoxLayout()
    h.setSpacing(12)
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
        box, row = panel("card", 13, 10, False)
        row.addWidget(mark(symbol, n, 36, 20))
        row.addWidget(label(caption, "sub"))
        row.addStretch()
        val = label("—", "num")
        win.metrics.append(val)
        row.addWidget(val)
        row.addSpacing(4)
        h.addWidget(box, 1)
        box.action(caption, lambda t=target: win.tabs.setCurrentIndex(t))


class Overview(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 9, 0, 0)
        outer.setSpacing(14)
        self.directions = []
        self.repo_rows = []
        for index, title, tab in [(0, "文件传输", 1), (1, "Git 仓库", 3)]:
            box, v = panel(pad=16, gap=8)
            outer.addWidget(box, 1)
            head = QHBoxLayout()
            v.addLayout(head)
            head.setSpacing(9)
            head.addWidget(label(title, "h"))
            if index:
                head.addWidget(label(str(len(c.REPOS)), "pill"))
            head.addStretch()
            jump = button("查看文件" if not index else "查看仓库", "next", "link")
            jump.setLayoutDirection(Qt.RightToLeft)
            jump.clicked.connect(lambda _, t=tab: win.tabs.setCurrentIndex(t))
            head.addWidget(jump)
            if index == 0:
                self.bridge = Bridge()
                v.addWidget(self.bridge, 1)
                for i, side in enumerate(["desktop", "laptop"]):
                    strip, row = panel("stripe", 8, 12, False)
                    row.addWidget(mark(["forward", "back"][i], i, 28, 17))
                    row.addWidget(label(["台式机  →  笔记本", "笔记本  →  台式机"][i], "strong"))
                    row.addStretch()
                    count = label("—", "strong")
                    row.addWidget(count)
                    self.directions.append((side, count))
                    v.addWidget(strip)
                self.tip = label("", "sub")
                self.tip.setWordWrap(True)
                self.tip.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
                v.addWidget(self.tip)
            else:
                scroll = QScrollArea()
                scroll.setFrameShape(QFrame.NoFrame)
                scroll.setWidgetResizable(True)
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                content = QWidget()
                rows = QVBoxLayout(content)
                rows.setContentsMargins(0, 2, 2, 0)
                rows.setSpacing(9)
                scroll.setWidget(content)
                scroll.setStyleSheet(
                    "QScrollArea, QScrollArea > QWidget > QWidget {background:transparent}"
                )
                scroll.viewport().setAutoFillBackground(False)
                content.setAutoFillBackground(False)
                v.addWidget(scroll, 1)
                if not c.REPOS:
                    rows.addStretch()
                    rows.addWidget(mark("branch", 2, 42, 23), 0, Qt.AlignCenter)
                    rows.addWidget(label("尚未登记 Git 仓库", "sub"), 0, Qt.AlignCenter)
                for name in c.REPOS:
                    strip, row = panel("stripe", 9, 10, False)
                    row.addWidget(mark("branch", 2, 32, 18))
                    caption = label(name, "strong")
                    caption.setToolTip(name)
                    caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                    detail = label("main", "small")
                    detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                    meta = QVBoxLayout()
                    meta.setSpacing(2)
                    meta.addWidget(caption)
                    meta.addWidget(detail)
                    row.addLayout(meta, 1)
                    status = label("待扫描", "small")
                    row.addWidget(status)
                    self.repo_rows.append((name, status, detail))
                    rows.addWidget(strip)
                rows.addStretch()
                self.git_note = label("", "sub")
                v.addWidget(self.git_note)

    def display(self, p=None, states=None):
        self.win.metrics[3].setToolTip("全部冲突与单边删除")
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
        for name, lab, detail in self.repo_rows:
            pair = p.get("git", {}).get(name, {}) if p else {}
            refs = [(info.get("ref") or "")[:7] for info in pair.values()]
            ref = next((x for x in refs if x), "")
            change_count = sum(
                len(info.get("changes", {})) + len(info.get("keys", {})) for info in pair.values()
            )
            revision = f"main   ·   {ref}" if ref else "main"
            detail.setText(revision + (f"   ·   {change_count} 处修改" if change_count else ""))
            state = states.get(name, "未选中" if p else "待扫描")
            i = 0 if state == "已对齐" else 3 if state == "需处理" else 1 if name in states else 4
            fg, bg = tone(i)
            lab.setText(state)
            if lab.property("status_color") != fg:
                lab.setProperty("status_color", fg)
                lab.setStyleSheet(
                    f"color:#{fg};background:#{bg};border-radius:8px;padding:4px 10px"
                )
        if not p:
            self.tip.setText("扫描后显示两个方向的文件数和大小。")
            self.git_note.setText(
                "扫描将核对远端 main 分支。" if c.REPOS else "可在首次配置中添加仓库。"
            )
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
