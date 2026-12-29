"""Review Codex transfers or a complete switch, then run one confirmed batch."""

import threading

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
)

import core as c
import cx_plan as cx
import file_changes as fc
import handoff
from appearance import Picker, button, label, mark, panel, recolor_buttons
from cx_backup_ui import CodexBackups
from cx_selection import Selection
from handoff_ui import DesktopReview, detail_lines, has_work
from motion import FlowBar, MotionTabs, dissolve
from sync import LABEL, Session, size
from sync_confirmation import confirm_sync


class Work(QThread):
    note = Signal(str)
    route = Signal(str)
    waiting = Signal(str)
    progress = Signal(object)
    result = Signal(object)

    def __init__(self, func):
        super().__init__()
        self.func = func

    def run(self):
        try:
            with Session(self.note.emit) as session:
                session.progress = lambda a, b, s: self.progress.emit((a, b, s))
                self.route.emit(session.route if len(session.nodes) == 2 else "")
                value = self.func(session, self.waiting.emit)
            self.result.emit((value, ""))
        except handoff.Cancelled:
            self.result.emit((None, "cancelled"))
        except Exception as e:
            self.result.emit((None, str(e) or type(e).__name__))


class CodexDialog(QDialog):
    def __init__(self, parent, switch=False):
        super().__init__(parent)
        self.switch = switch
        self.scope = list(parent.selection) if switch else None
        self.target = LABEL[c.OTHER]
        self.changed_data = False
        name = "切换到" + self.target if switch else "Codex 同步"
        self.setWindowTitle("TwinSync  ·  " + name)
        self.resize(1150, 740 if switch else 708)
        self.setMinimumSize(990, 600)
        self.busy = False
        self.snapshot = None
        self.work = None
        self.cancel = threading.Event()
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 18, 22, 16)
        v.setSpacing(10)
        head = QHBoxLayout()
        v.addLayout(head)
        head.addWidget(mark(c.OTHER if switch else "branch", 0 if switch else 2, 40, 23))
        head.addSpacing(5)
        title = QVBoxLayout()
        title.setSpacing(2)
        head.addLayout(title, 1)
        title.addWidget(label(name, "h"))
        hint = label(
            "当前目录范围内的文件与 Git 仓库，加上所选 Codex 内容。双向核对后再确认。"
            if switch
            else "近 14 天主对话    ·    两端已有的旧对话只更新名称和项目    ·    排除归档和子对话",
            "small",
        )
        hint.setWordWrap(True)
        title.addWidget(hint)
        self.route = label("", "small")
        head.addWidget(self.route)
        self.backup = button("旧备份", "backup", "plain")
        self.backup.clicked.connect(self.backups)
        head.addWidget(self.backup)
        self.backup.setVisible(c.has_legacy_backups(*c.CODEX_BACKUP_DIRS))
        self.manual_btn = button("手动同步", "sync")
        self.manual_btn.setVisible(not switch)
        self.manual_btn.clicked.connect(self.open_manual)
        head.addWidget(self.manual_btn)
        self.scan = button("扫描差异", "scan")
        self.scan.clicked.connect(self.preview)
        head.addWidget(self.scan)
        self.go = button("确认切换" if switch else "同步选中项", "sync", "primary")
        self.go.clicked.connect(self.apply)
        head.addWidget(self.go)
        self.options, opts = panel("toolbar", 11, 14, False)
        v.addWidget(self.options)
        if switch:
            opts.addWidget(label("Codex", "strong"))
        self.flags = {}
        for text, key in [
            ("聊天", "chats"),
            ("AGENTS.md", "rules"),
            ("自定义技能", "skills"),
            ("主动记忆", "notes"),
        ]:
            b = QCheckBox(text)
            b.setChecked(True)
            self.flags[key] = b
            opts.addWidget(b)
            b.toggled.connect(self.reset)
        opts.addStretch()
        opts.addWidget(label("完整记忆", "small"))
        self.memory = Picker()
        for text, value in [
            ("不同步", ""),
            ("台式机 → 笔记本", "desktop"),
            ("笔记本 → 台式机", "laptop"),
        ]:
            self.memory.addItem(text, value)
        self.memory.setToolTip("整库覆盖包含主动记忆。需明确方向，另行勾选后两端均要退出。")
        opts.addWidget(self.memory)
        self.memory.currentIndexChanged.connect(self.reset)
        self.summary = label("", "strong")
        self.summary.setWordWrap(True)
        v.addWidget(self.summary)
        self.selection = Selection()
        self.desktop = None
        if switch:
            self.tabs = MotionTabs()
            v.addWidget(self.tabs, 1)
            self.desktop = DesktopReview()
            self.tabs.addTab(self.desktop, "文件与 Git")
            self.tabs.addTab(self.selection, "Codex")
            self.desktop.changed.connect(self.count)
        else:
            v.addWidget(self.selection, 1)
        self.selection.changed.connect(self.count)
        self.progress = FlowBar()
        self.progress.setFixedHeight(4)
        self.progress.setTextVisible(False)
        self.progress.hide()
        v.addWidget(self.progress)
        self.status = label("", "sub")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        foot = QHBoxLayout()
        v.addLayout(foot)
        self.wait = QCheckBox("等待 Codex 退出后自动同步")
        self.wait.setChecked(True)
        self.wait.setToolTip(
            "在此窗口等待手动退出，期间可取消。不会强制关闭进程或创建长期后台任务。"
        )
        self.reopen = QCheckBox(
            "完成后在" + self.target + "打开 Codex" if switch else "完成后重新打开 Codex"
        )
        self.reopen.setToolTip(
            "只在成功复查后启动目标端。" if switch else "仅重新打开原来运行过且此次需要退出的设备。"
        )
        foot.addWidget(self.wait)
        foot.addSpacing(12)
        foot.addWidget(self.reopen)
        foot.addStretch()
        self.details = button("查看结果", "history", "link")
        self.details.clicked.connect(self.show_details)
        foot.addWidget(self.details)
        self.stop = button("取消等待")
        self.stop.clicked.connect(self.cancel_wait)
        self.stop.hide()
        foot.addWidget(self.stop)
        self.close_button = button("关闭")
        self.close_button.clicked.connect(self.reject)
        foot.addWidget(self.close_button)
        self.refresh_key = QShortcut(QKeySequence("F5"), self)
        self.refresh_key.activated.connect(self.preview)
        self.find_key = QShortcut(QKeySequence.Find, self)
        self.find_key.activated.connect(self.focus_search)
        recolor_buttons(self)
        self.reset()
        if switch:
            QTimer.singleShot(0, self, self.preview)

    def open_manual(self):
        if self.busy:
            return
        from manual_dialog import ManualDialog

        dialog = ManualDialog(self, [], True)
        dialog.exec()
        if dialog.changed_data:
            self.changed_data = True
            self.reset()
            self.summary.setText("手动操作已结束，请重新扫描。")
        dialog.deleteLater()

    def backups(self):
        if self.busy:
            return
        dlg = CodexBackups(self)
        dlg.exec()
        dlg.deleteLater()
        self.reset()

    def reset(self):
        self.highlight(False)
        self.snapshot = None
        self.go.setEnabled(False)
        self.selection.clear()
        self.route.clear()
        if self.desktop:
            self.desktop.clear()
        self.flags["notes"].setEnabled(not self.memory.currentData())
        self.summary.setText(
            "整库覆盖包含接收端两版记忆和笔记，请核对方向。"
            if self.memory.currentData()
            else "扫描后可分别核对文件、仓库和 Codex。"
            if self.switch
            else "同名项目自动匹配，未归入项目的聊天仍保留在项目外。"
        )
        self.status.setText("扫描只读取差异。确认前不会传输内容，也不会强制退出 Codex。")
        self.details.hide()
        self.messages = []
        self.go.setText("确认切换" if self.switch else "同步选中项")

    def show_details(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("本次结果")
        dlg.resize(760, 440)
        box = QVBoxLayout(dlg)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(self.messages))
        box.addWidget(text)
        close = button("关闭")
        close.clicked.connect(dlg.accept)
        box.addWidget(close, 0, Qt.AlignRight)
        dlg.exec()
        dlg.deleteLater()

    def count(self, *_):
        if self.busy or not self.snapshot:
            return
        selected = self.selection.selected()
        jobs = [j for _, _, js in selected for j in js]
        need = [
            LABEL[s]
            for s in sorted(cx.receivers(jobs))
            if LABEL[s] in self.snapshot["codex"]["running"]
        ]
        p = self.snapshot["ordinary"]
        actions = self.desktop.actions() if p else {}
        hidden = self.selection.hidden_count()
        text = f"已选 {len(selected)} 项" + (f"，含筛选隐藏的 {hidden} 项" if hidden else "")
        if self.switch:
            text = "Codex " + text + f"    ·    已指定处理方式 {len(actions)} 项"
        self.wait.setEnabled(bool(cx.receivers(jobs)))
        self.reopen.setEnabled(self.switch or bool(cx.receivers(jobs)))
        self.go.setEnabled(bool(selected or actions or has_work(p)) and not (p and p["errors"]))
        self.go.setText("确认切换" if self.switch else f"同步选中项（{len(selected)}）")
        if p and p["errors"]:
            text = "桌面扫描有错误，请核对扫描提示并重扫。"
        elif self.snapshot["error"]:
            text += "    ·    Codex 未完成扫描，详见结果"
        elif need:
            text += "    ·    需退出 Codex 的设备    " + "、".join(need)
        else:
            text += "    ·    执行前将再次核对"
        self.status.setText(text)
        self.highlight(bool(need))

    def show_plan(self, snap):
        self.snapshot = snap
        plan = snap["codex"]
        p = snap["ordinary"]
        self.selection.set_plan(plan)
        n = sum(bool(r["choices"]) for r in plan["rows"])
        skip = len(plan["rows"]) - n
        if p:
            self.desktop.show_plan(p)
            f, g, x = handoff.counts(p)
            self.tabs.setTabText(0, f"文件与 Git   {f + g + x}")
            self.tabs.setTabText(1, f"Codex   {len(plan['rows'])}")
            self.tabs.setCurrentIndex(0 if f + g + x or p["errors"] else 1 if plan["rows"] else 0)
            summary = f"文件与目录 {f} 项    ·    Git 待处理 {g} 个    ·    冲突与删除 {x} 项    ·    Codex 可处理 {n} 项，跳过 {skip} 项"
            if not (f + g + x + len(plan["rows"]) or handoff.issues(snap)):
                summary = self.target + "已就绪，所选范围没有差异。"
        else:
            summary = (
                f"主对话    台式机 {plan['counts'][0]} 条    ·    笔记本 {plan['counts'][1]} 条    ·    "
                if "chats" in plan["flags"]
                else ""
            )
            summary += (
                f"可处理 {n} 项    ·    跳过 {skip} 项" if plan["rows"] else "所选范围没有差异"
            )
        self.summary.setText(summary)
        self.summary.setToolTip(
            "同名本地项目  " + "、".join(plan["projects"]) if plan["projects"] else ""
        )
        self.messages = handoff.issues(snap)
        if self.snapshot["error"]:
            self.messages.insert(0, "可取消勾选不兼容的类别，再点「扫描差异」。")
        self.details.setVisible(bool(self.messages))
        self.count()

    def set_busy(self, value):
        self.busy = value
        self.progress.setVisible(value)
        self.progress.setRange(0, 0)
        for w in (
            self.close_button,
            self.options,
            self.scan,
            self.tabs if self.switch else self.selection,
            self.wait,
            self.reopen,
            self.details,
            self.backup,
            self.manual_btn,
        ):
            w.setEnabled(not value)
        self.go.setEnabled(False)
        self.stop.hide()

    def waiting(self, text):
        self.highlight(bool(text))
        self.stop.setText("取消等待" if text else "取消同步")
        self.stop.show()
        self.stop.setEnabled(not self.cancel.is_set())
        if text:
            self.summary.setText("等待 Codex 退出    ·    尚未开始写入")
            self.status.setText(text)
        else:
            self.summary.setText("正在同步已确认的内容…")

    def cancel_wait(self):
        self.cancel.set()
        self.stop.setEnabled(False)
        self.status.setText("正在安全停止，已完成的操作将保留。")

    def transfer(self, data):
        n, total, speed = data
        if total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, int(1000 * n / total)))
            eta = f"   ·   预计剩余 {int((total - n) / speed)} 秒" if speed and total > n else ""
            self.status.setText(
                f"已传输 {size(n)} / {size(total)}    ·    {n / total:.1%}    ·    {size(speed)}/s"
                + eta
            )

    def run(self, func, applying):
        self.highlight(False)
        self.set_busy(True)
        self.cancel = threading.Event()
        self.summary.setText("正在核对执行条件…" if applying else "正在读取两台电脑的差异…")
        self.work = Work(func)
        self.work.note.connect(self.status.setText)
        self.work.route.connect(self.route.setText)
        self.work.waiting.connect(self.waiting)
        self.work.progress.connect(self.transfer)
        self.applying = applying
        self.work.result.connect(self.finished_work)
        self.work.start()

    def finished_work(self, result):
        value, error = result
        self.work.wait()
        self.set_busy(False)
        if error:
            if self.applying and (error == "cancelled" or "请先完全退出" in error):
                self.count()
            else:
                self.reset()
            self.summary.setText(
                "已取消，未开始写入。"
                if error == "cancelled"
                else "同步暂停"
                if self.applying
                else "扫描未完成"
            )
            if error != "cancelled":
                self.status.setText(error[:250])
                self.status.setToolTip(error)
            return
        if not self.applying:
            self.show_plan(value)
            return
        self.changed_data = True
        self.reset()
        if value["after"]:
            self.show_plan(value["after"])
        self.summary.setText(handoff.report(value))
        if value["errors"]:
            self.highlight(True)
        elif self.snapshot and not handoff.issues(self.snapshot):
            dissolve(self.go)
        self.messages = list(dict.fromkeys(value["errors"] + value["notes"] + self.messages))
        self.details.setVisible(bool(self.messages))
        if self.messages:
            self.status.setText(self.messages[0][:150])
        elif not self.snapshot:
            self.status.setText("请重新扫描。")
        elif not self.go.isEnabled():
            self.status.setText("本次结果已记录到历史。")

    def preview(self):
        if self.busy:
            return
        self.reset()
        flags = [k for k, b in self.flags.items() if b.isChecked()]
        source = self.memory.currentData()
        self.run(lambda s, _: handoff.preview(s, self.scope, flags, source), False)

    def apply(self):
        if self.busy or not self.snapshot or not self.go.isEnabled():
            return
        snap = self.snapshot
        p = snap["ordinary"]
        picks = self.selection.selected()
        jobs = [j for _, _, js in picks for j in js]
        wait = self.wait.isChecked() and self.wait.isEnabled()
        reopen = self.reopen.isChecked() and self.reopen.isEnabled()
        actions = self.desktop.actions() if self.desktop else {}
        hidden = self.selection.hidden_count()
        sides = "、".join(LABEL[s] for s in sorted(cx.receivers(jobs)))
        lines = []
        details = []
        if p:
            f, g, x = handoff.counts(p)
            lines.append(
                f"文件与目录 {f} 项，处理冲突与删除 {len(actions)} 项，跳过 {x - len(actions)} 项。"
            )
            if g:
                lines.append(f"{g} 个仓库将同步 main，可能提交并推送，公开仓库中的提交将公开。")
            if snap["error"]:
                lines.append("Codex 扫描失败，本次不会传输 Codex。")
            details.extend(detail_lines(p, actions))
        lines.append(f"Codex 已选 {len(picks)} 项，共 {len(jobs)} 次操作。")
        if jobs and all(j.get("metadata_only") for j in jobs):
            lines.append("所选 Codex 项仅更新名称或项目归属，聊天记录保持不变。")
        elif jobs:
            lines.append("直接覆盖接收端旧版本，不留备份。")
        if hidden:
            lines.append(f"包含筛选隐藏的 {hidden} 项。")
        if sides:
            lines.append(
                ("等待手动退出后自动继续，请退出" if wait else "请事先完全退出")
                + sides
                + "的 Codex。"
            )
        if reopen:
            lines.append(
                "成功后在" + self.target + "打开 Codex。"
                if p
                else "成功后重新打开需要退出且原先在运行的 Codex。"
            )
        if any(j["kind"] == "memory" for j in jobs):
            lines.append("完整记忆将覆盖接收端两版记忆和主动笔记。")
        if any(r["kind"] in ("规则", "技能") for _, r, _ in picks):
            lines.append("规则和技能会影响新对话，请核对来源。")
        deletes = fc.deletion_list(p, [k for k, v in actions.items() if v == "remove"]) if p else []
        for i, row, selected in picks:
            action = self.selection.actions[i]
            if selected[0].get("older_pair"):
                job = selected[0]
                kept = job["dst"] if job.get("rename_source") else job["src"]
                target = job.get("project", kept["project"]) or "无项目"
                action += "（仅更新旧对话信息，保留「" + kept["title"] + "」 · " + target + "）"
            elif selected[0].get("rename") or selected[0].get("rename_source"):
                job = selected[0]
                kept = job["dst"] if job.get("rename_source") else job["src"]
                action = LABEL[job["side"]] + " → " + LABEL[cx.OTHER[job["side"]]]
                action += (
                    "（"
                    + row["status"].replace("，请选方向", "")
                    + "，保留「"
                    + kept["title"]
                    + "」）"
                )
            elif any("project" in job for job in selected):
                action += "（" + row["status"] + "）"
            details.append(f"{action} · {row['project'] or row['kind']} · {row['title']}")
        question = "确认双向同步，准备切换到" + self.target + "？" if p else "执行所选 Codex 同步？"
        if confirm_sync(
            self,
            "确认同步",
            question,
            "\n".join(lines),
            details,
            deletes,
            any(j["kind"] == "memory" for j in jobs),
        ):
            self.run(
                lambda s, notify: handoff.execute(
                    s, snap, jobs, actions, wait, reopen, self.cancel, notify
                ),
                True,
            )

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            event.accept()

    def highlight(self, active):
        if active:
            from appearance import tone

            fg, bg = tone(3)
            self.status.setStyleSheet(
                f"color:#{fg};background:#{bg};padding:7px 10px;border-radius:6px;font-weight:600"
            )
        else:
            self.status.setStyleSheet("")

    def focus_search(self):
        if self.busy:
            return
        if self.switch:
            self.tabs.setCurrentIndex(1)
        self.selection.find.setFocus()
        self.selection.find.selectAll()
