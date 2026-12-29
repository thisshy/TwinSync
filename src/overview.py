from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

import core as c
from appearance import button, label, mark, panel, tone
from sync import size
from visuals import Bridge


def build_stats(win, layout):
    h = QHBoxLayout()
    h.setSpacing(12)
    layout.addLayout(h)
    win.metrics = []
    win.stat_cards = []
    for n, (caption, symbol, target) in enumerate(
        [
            ("待传输文件", "file", 1),
            ("传输大小", "storage", 1),
            ("Git 待处理", "branch", 3),
            ("待决定", "alert", 2),
        ]
    ):
        box, row = panel("card", 13, 10, False)
        symbol = mark(symbol, n, 36, 20)
        row.addWidget(symbol)
        win.stat_cards.append((box, symbol))
        row.addWidget(label(caption, "sub"))
        row.addStretch()
        val = label("—", "num")
        win.metrics.append(val)
        row.addWidget(val)
        row.addSpacing(4)
        h.addWidget(box, 1)
        box.action(caption, lambda t=target: win.tabs.setCurrentIndex(t))


def fit_stats(win):
    compact = win.width() < 1080 or win.height() < 725 or win.busy
    mode = win.plan["mode"] if win.plan else ("all", "git", "files")[win.mode.currentIndex()]
    narrow = win.width() < 1080
    win.private.setText("含私有库密钥" if narrow else "允许提交私有库密钥")
    win.private.setToolTip("允许在本次 Git 提交中包含指定私有库密钥")
    win.centralWidget().layout().setSpacing(6 if compact else 10)
    for i, (box, symbol) in enumerate(win.stat_cards):
        box.setVisible(mode == "all" or (i == 2) == (mode == "git"))
        if box.property("compact") == compact:
            continue
        box.setProperty("compact", compact)
        box.setMinimumHeight(38 if compact else 68)
        box.layout().setContentsMargins(12, 4 if compact else 13, 12, 4 if compact else 13)
        symbol.setVisible(not compact)
        win.metrics[i].setStyleSheet("font:600 12pt 'Segoe UI'" if compact else "")
    win.overview.panels[0].setVisible(mode != "git")
    win.overview.panels[1].setVisible(mode != "files")


class Overview(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 9, 0, 0)
        outer.setSpacing(14)
        self.directions = []
        self.repo_rows = []
        self.panels = []
        for index, title, tab in [(0, "文件传输", 1), (1, "Git 仓库", 3)]:
            box, v = panel(pad=16, gap=8)
            self.panels.append(box)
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
                self.unselected = button("", "", "link")
                self.unselected.setCheckable(True)
                self.unselected.toggled.connect(self.filter_repos)
                rows.addWidget(self.unselected)
                rows.addStretch()
                self.git_note = label("", "sub")
                v.addWidget(self.git_note)

    def filter_repos(self):
        hidden = 0
        show = self.unselected.isChecked()
        for _, lab, _ in self.repo_rows:
            outside = lab.text() == "未选中"
            hidden += outside
            lab.parentWidget().setVisible(not outside or show)
        self.unselected.setVisible(bool(hidden))
        self.unselected.setText(("收起" if show else "展开") + f"未选仓库（{hidden}）")

    def update_files(self, p, totals, unresolved):
        scanned = bool(
            p
            and p["mode"] != "git"
            and p["online"]
            and "base" in p
            and not any("暂停本次文件复制" in err for err in p["errors"])
        )
        for side, count in self.directions:
            n = totals.sent[side]
            text = f"{n:,} 个   ·   {size(totals.sizes[side])}" if n else "0 个"
            count.setText(text if scanned else "—")
        values = (
            f"{sum(totals.sent.values()):,}",
            size(sum(totals.sizes.values())),
            f"{unresolved:,}",
        )
        for index, value in zip((0, 1, 3), values):
            self.win.metrics[index].setText(value if scanned else "—")
        self.win.metrics[3].setToolTip("尚未指定处理方式或已跳过的冲突与单边删除")
        if scanned:
            bits = [f"内容一致 {len(p['equal']):,} 个"]
            for key, n in (
                ("改名或移动", totals.moves),
                ("移动并更新", totals.edited),
                ("新建目录", totals.actions["新建目录"]),
            ):
                if n:
                    bits.append(f"{key} {n:,}")
            self.tip.setText("    ·    ".join(bits))
        else:
            self.tip.setText(
                "本次未完成双机文件比对。" if p else "连接后扫描，核对两个方向的文件数和大小。"
            )

    def display(self, p=None, states=None):
        fit_stats(self.win)
        states = states or {}
        git = sum(tag != "已对齐" for tag in states.values())
        self.win.metrics[2].setText(str(git) if states else "—")
        self.update_files(p, self.win.files.totals, self.win.unresolved)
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
            lab.setText("与远端一致" if state == "已对齐" and not p["online"] else state)
            if lab.property("status_color") != fg:
                lab.setProperty("status_color", fg)
                lab.setStyleSheet(
                    f"color:#{fg};background:#{bg};border-radius:8px;padding:4px 10px"
                )
        self.filter_repos()
        if p:
            self.git_note.setText(
                f"已检查 {len(states)} 个仓库    ·    {git} 个待处理"
                if states
                else "本次范围不含 Git 仓库。"
            )
        else:
            self.git_note.setText(
                "扫描将核对远端 main 分支。" if c.REPOS else "可在首次配置中添加仓库。"
            )
