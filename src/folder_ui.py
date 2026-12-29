"""Desktop, repository and custom folder scope picker."""

from pathlib import Path, PureWindowsPath

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

import core as c
import folder_roots as roots
from appearance import EmptyState, button, icon, label, panel, recolor_buttons, section, tone


class AddFolder(QDialog):
    def __init__(self, parent, info):
        super().__init__(parent)
        self.info = info
        self.setWindowTitle("添加文件夹")
        self.setMinimumWidth(490)
        self.resize(570, 350)
        main = QVBoxLayout(self)
        main.setContentsMargins(20, 18, 20, 18)
        main.setSpacing(14)
        main.addLayout(section("添加桌面以外的文件夹", "folder", 1))
        hint = label("选择本机文件夹，再核对另一台电脑上的路径。两端路径可以不同。", "sub")
        hint.setWordWrap(True)
        main.addWidget(hint)
        form = QFormLayout()
        form.setSpacing(10)
        self.paths = {s: QLineEdit() for s in roots.SIDES}
        self.title = QLineEdit()
        self.title.setMaxLength(80)
        self.title.setPlaceholderText("默认使用本机文件夹名")
        self.title.textEdited.connect(self.custom_title)
        self.paths[c.OTHER].textEdited.connect(self.custom_path)
        self.paths[c.SIDE].textChanged.connect(self.suggest)
        self.title_edited = self.path_edited = False
        row = QHBoxLayout()
        row.addWidget(self.paths[c.SIDE], 1)
        choose = button("浏览…", "folder")
        choose.clicked.connect(self.browse)
        row.addWidget(choose)
        form.addRow(roots.LABEL[c.SIDE] + "（本机）", row)
        self.path_hint = label("等待选择本机文件夹", "small")
        self.paths[c.OTHER].setAccessibleName(roots.LABEL[c.OTHER] + "路径")
        self.paths[c.SIDE].setAccessibleName(roots.LABEL[c.SIDE] + "本机路径")
        self.paths[c.OTHER].setPlaceholderText("可单独填写对端路径")
        form.addRow(roots.LABEL[c.OTHER], self.paths[c.OTHER])
        form.addRow("", self.path_hint)
        form.addRow("显示名称", self.title)
        box, fields = panel(pad=16)
        fields.addLayout(form)
        main.addWidget(box)
        note = label("添加后只调整同步范围。确认文件同步时才会创建缺失的对端目录。", "small")
        note.setWordWrap(True)
        main.addWidget(note)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        ok = button("添加", "", "primary")
        ok.clicked.connect(self.submit)
        actions.addWidget(ok)
        main.addLayout(actions)
        recolor_buttons(self)

    def custom_title(self, text):
        self.title_edited = bool(text)

    def custom_path(self, text):
        self.path_edited = bool(text)
        self.describe_path("自定义路径，待核对" if text else "请填写对端路径")

    def describe_path(self, note):
        if note != self.path_hint.text() and self.isVisible() and QAccessible.isActive():
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self.path_hint, note))
        self.path_hint.setText(note)
        self.paths[c.OTHER].setAccessibleDescription(note)

    def browse(self):
        path = QFileDialog.getExistingDirectory(
            self,
            "选择本机普通文件夹",
            self.paths[c.SIDE].text() or str(Path.home()),
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if path:
            self.paths[c.SIDE].setText(str(Path(path)))

    def suggest(self, text):
        if not self.title_edited:
            self.title.setText(PureWindowsPath(text.strip()).name)
        if not self.path_edited:
            try:
                other = roots.suggest(text, Path.home(), self.info.get(c.OTHER, {}).get("home"))
            except ValueError:
                other = ""
            self.paths[c.OTHER].setText(other)
            self.describe_path("自动填入，待核对" if other else "请先填写有效的本机路径")

    def submit(self):
        try:
            self.entry = roots.mapping(
                self.title.text() or PureWindowsPath(self.paths[c.SIDE].text()).name,
                *(self.paths[s].text() for s in roots.SIDES),
            )
            folder = roots._safe_root(self.entry[c.SIDE])
            roots.require(folder.is_dir(), "请选择本机已存在的普通文件夹")
            roots._validate({**self.parent().pairs, roots.key_for(self.entry): self.entry})
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "无法添加", str(exc))
            return
        self.accept()


def inspect_folders(session, _):
    return {side: n.scope_info() for side, n in session.nodes.items()}


def merge_info(info):
    return roots.combine(v["config"] for v in info.values())


class Scopes(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("选择同步目录")
        self.resize(980, 630)
        self.setMinimumSize(660, 460)
        self.win = win
        self.cached = win.prefs.get("peer_directory_list", {})
        self.info = {c.SIDE: roots.scope_info()}
        self.initial = merge_info(self.info)
        self.pairs = dict(self.initial["items"])
        self.chosen = set(win.selection)
        self.known = {}
        self.work = None
        self.loaded = set()
        self.pending = []
        for key in list(win.known_dirs) + list(self.chosen):
            parts = key.split("/")
            for i in range(1, len(parts)):
                self.known.setdefault("/".join(parts[:i]), set()).add("/".join(parts[: i + 1]))
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        title = section("选择同步目录", "folder", 1)
        self.reload = button("刷新目录", "scan")
        self.reload.clicked.connect(self.fetch)
        title.addWidget(self.reload)
        self.add = button("添加文件夹", "folder", "primary")
        self.add.clicked.connect(self.add_folder)
        title.addWidget(self.add)
        v.addLayout(title)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索目录名称或两端路径")
        self.search.setAccessibleName("搜索目录名称或两端路径")
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.search, 1)
        self.custom = QCheckBox("只看自定义")
        self.single = QCheckBox("仅一端存在")
        filters.addWidget(self.custom)
        filters.addWidget(self.single)
        self.reset_filters = button("清除筛选")
        self.reset_filters.clicked.connect(self.clear_filters)
        filters.addWidget(self.reset_filters)
        v.addLayout(filters)
        select = QHBoxLayout()
        self.all = QCheckBox("全部目录（含今后新增的桌面目录）")
        self.all.setChecked(not self.chosen)
        self.all.toggled.connect(self.set_all)
        select.addWidget(self.all)
        select.addStretch()
        self.count = label("", "small")
        select.addWidget(self.count)
        v.addLayout(select)
        self.tree = tree = QTreeWidget()
        tree.setAccessibleName("同步目录。空格勾选，右方向键展开目录")
        tree.setColumnCount(4)
        tree.setHeaderLabels(["目录", "台式机", "笔记本", "状态"])
        tree.setSelectionMode(QAbstractItemView.SingleSelection)
        tree.setTextElideMode(Qt.ElideMiddle)
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        tree.header().setSectionResizeMode(2, QHeaderView.Stretch)
        tree.setColumnWidth(0, 230)
        tree.setColumnWidth(3, 95)
        tree.setUniformRowHeights(True)
        tree.setAlternatingRowColors(True)
        tree.itemExpanded.connect(self.load)
        tree.itemChanged.connect(self.toggle)
        tree.currentItemChanged.connect(self.inspect)
        v.addWidget(tree, 1)
        self.empty = EmptyState(tree, "没有匹配的目录")
        self.search.textChanged.connect(self.filter)
        self.custom.toggled.connect(self.filter)
        self.single.toggled.connect(self.filter)
        self.detail = label("", "small")
        self.detail.setWordWrap(True)
        v.addWidget(self.detail)
        self.paths = {}
        self.copy_buttons = {}
        for side in roots.SIDES:
            row = QHBoxLayout()
            row.addWidget(label(roots.LABEL[side], "sub"))
            path = self.paths[side] = QLineEdit()
            path.setReadOnly(True)
            path.setAccessibleName(roots.LABEL[side] + "完整路径")
            path.setPlaceholderText("选择一行查看完整路径")
            row.addWidget(path, 1)
            copy = self.copy_buttons[side] = button("复制路径")
            copy.setAccessibleName("复制" + roots.LABEL[side] + "路径")
            copy.clicked.connect(lambda _, s=side: self.copy_path(s))
            row.addWidget(copy)
            v.addLayout(row)
        footer = QHBoxLayout()
        self.clear = button("清空勾选")
        self.clear.clicked.connect(lambda: self.set_all(False))
        footer.addWidget(self.clear)
        self.remove = button("解除关联")
        self.remove.setToolTip("只取消自定义目录的同步关联，两端文件均保留")
        self.remove.clicked.connect(self.remove_folder)
        footer.addWidget(self.remove)
        self.message = label("", "small")
        self.message.setWordWrap(True)
        footer.addWidget(self.message, 1)
        self.cancel = button("取消")
        self.cancel.clicked.connect(self.reject)
        footer.addWidget(self.cancel)
        self.save = button("确定", "", "primary")
        self.save.clicked.connect(self.submit)
        footer.addWidget(self.save)
        v.addLayout(footer)
        for control in self.findChildren(QPushButton):
            control.setAutoDefault(False)
        self.search.setFocus()
        self.render()
        self.message.setText("对端为上次清单" if self.cached else "仅本机 · 可刷新两端目录")
        recolor_buttons(self)
        self.first_show = True

    def showEvent(self, event):
        super().showEvent(event)
        if self.first_show:
            self.first_show = False
            if self.win.online is not False:
                QTimer.singleShot(0, self, self.fetch)

    def render(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        self.items = {}
        self.loaded.clear()
        self.pending.clear()
        top = set(c.REPOS) | {"."} | set(self.pairs)
        listed = (
            [*self.win.folders, *self.cached.get("folders", ())] if c.OTHER not in self.info else []
        )
        for meta in self.info.values():
            listed.extend(meta["folders"])
        for k in listed + list(self.chosen):
            key = k.split("/")[0]
            if not roots.root_key(key):
                top.add(key)
        self.chosen = {k for k in self.chosen if k.split("/")[0] in top}
        self.folders = sorted(
            top, key=lambda k: (k != ".", not bool(roots.root_key(k)), k.casefold())
        )
        for key in self.folders:
            self.insert(self.tree, key)
        self.insert_apps()
        self.tree.blockSignals(False)
        for k in sorted(self.chosen):
            parts = k.split("/")
            for i in range(1, len(parts)):
                item = self.items.get("/".join(parts[:i]))
                if item:
                    item.setExpanded(True)
        self.refresh()

    def insert_apps(self):
        for name, symbol in (("晴历", "calendar"), ("知己", "chat"), ("Codex", "branch")):
            node = QTreeWidgetItem(self.tree)
            node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            node.setText(0, " " + name)
            node.setIcon(0, icon(symbol, "#" + tone(4)[0]))
            node.setText(3, "独立手动")
            for column, side in enumerate(roots.SIDES, 1):
                data = self.info.get(side, self.cached)
                if name == "晴历":
                    path = data.get("calendar", r"%LOCALAPPDATA%\QingLi\Sync")
                elif name == "知己":
                    path = data.get("zhiji", r"D:\长期使用\知己\data")
                else:
                    path = str(PureWindowsPath(data.get("home", roots.PROFILE)) / ".codex")
                node.setText(column, path)
                node.setToolTip(column, path)
            node.setToolTip(0, "通过主窗口单独操作，仅同步选定的数据")

    def location(self, side, key):
        base, _, suffix = key.partition("/")
        data = self.info.get(side, self.cached)
        home = data.get("home", roots.PROFILE)
        pair = self.pairs.get(base)
        if pair:
            folder = roots.expand(pair[side], home)
        else:
            folder = PureWindowsPath(data.get("desktop", str(PureWindowsPath(home) / "Desktop")))
            if base != ".":
                folder = folder / base
        return str(folder / suffix) if suffix else str(folder)

    def insert(self, parent, key):
        node = QTreeWidgetItem(parent)
        self.items[key] = node
        node.setData(0, Qt.UserRole, key)
        pair = self.pairs.get(key)
        name = pair["name"] if pair else "桌面散放文件" if key == "." else key.split("/")[-1]
        repo = key in c.REPOS
        node.setText(0, " " + name + ("  ·  自定义" if pair else "  ·  Git" if repo else ""))
        node.setIcon(
            0, icon("branch" if repo else "folder", "#" + tone(2 if repo else 1 if pair else 0)[0])
        )
        node.setCheckState(0, Qt.Checked if self.active(key) else Qt.Unchecked)
        for col, side in enumerate(roots.SIDES, 1):
            value = self.location(side, key)
            node.setText(col, value)
            node.setToolTip(col, value)
        node.setToolTip(0, node.text(1) + "\n" + node.text(2))
        if "/" not in key:
            present = [
                s
                for s, data in self.info.items()
                if key in (data["present"] if pair else data["folders"])
            ]
            if pair and key not in self.initial["items"]:
                status = "待添加"
            elif len(self.info) < 2:
                status = "待核对"
            elif len(present) == 2:
                status = "两端都有"
            elif present:
                status = "仅" + roots.LABEL[present[0]]
            else:
                status = "待核对"
            node.setText(3, status)
        if not repo and key != ".":
            node.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

    def inspect(self, item, *_):
        key = item.data(0, Qt.UserRole) if item else ""
        self.remove.setEnabled(not self.work and key in self.pairs)
        if item and not key:
            note = "独立手动同步。请从主窗口打开，不参与「全部目录」。"
        elif key in self.pairs:
            note = "解除关联只会移出同步范围，两端文件均保留。"
        else:
            note = "展开普通目录可选子目录。Git 仓库整体同步。晴历、知己和 Codex 单独同步。"
        self.detail.setText(note)
        for col, side in enumerate(roots.SIDES, 1):
            value = item.text(col) if item else ""
            path = self.paths[side]
            if path.text() != value:
                path.setText(value)
                path.setToolTip(value)
                path.setCursorPosition(0)
            copy = self.copy_buttons[side]
            copy.setText("复制路径")
            copy.setEnabled(bool(value))

    def copy_path(self, side):
        path = self.paths[side].text()
        if path:
            QApplication.clipboard().setText(path)
            self.copy_buttons[side].setText("已复制")

    def clear_filters(self):
        self.search.clear()
        self.custom.setChecked(False)
        self.single.setChecked(False)

    def filter(self):
        # Filter whole roots so a parent never silently checks hidden siblings.
        term = self.search.text().strip().casefold().replace("/", "\\")
        custom, single = self.custom.isChecked(), self.single.isChecked()
        filtered = bool(term or custom or single)
        self.reset_filters.setEnabled(filtered)
        for control in (self.all, self.clear):
            control.setEnabled(not self.work and not filtered)
            control.setToolTip("清除筛选后可更改全部目录" if filtered else "")
        hidden = set()
        visible = 0
        matched_parents = {
            key.partition("/")[0]
            for key, child in self.items.items()
            if term and "/" in key and any(term in child.text(col).casefold() for col in range(3))
        }
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            key = item.data(0, Qt.UserRole)
            show = (
                (not custom or key in self.pairs)
                and (not single or item.text(3) in ("仅台式机", "仅笔记本"))
                and (
                    not term
                    or key in matched_parents
                    or any(term in item.text(col).casefold() for col in range(3))
                )
            )
            item.setHidden(not show)
            if show:
                visible += 1
            elif key:
                hidden.add(key)
        current = self.tree.currentItem()
        if current and (
            current.isHidden() or (current.data(0, Qt.UserRole) or "").partition("/")[0] in hidden
        ):
            self.tree.setCurrentItem(None)
        self.inspect(self.tree.currentItem())
        self.empty.setText(
            "请刷新两端目录后核对" if single and len(self.info) < 2 else "没有匹配的目录"
        )
        self.empty.setVisible(not visible)
        chosen = self.folders if self.all.isChecked() else self.chosen
        omitted = sum(key.partition("/")[0] in hidden for key in chosen)
        text = f"已选 {len(chosen)} 项"
        if filtered:
            text += f"    ·    其中 {omitted} 项被筛选隐藏"
        else:
            text += f"    ·    自定义 {len(self.pairs)} 个"
        self.count.setText(text)

    def active(self, key):
        return self.all.isChecked() or any(key == k or key.startswith(k + "/") for k in self.chosen)

    def refresh(self):
        prev = self.tree.blockSignals(True)
        parents = {
            "/".join(k.split("/")[:i]) for k in self.chosen for i in range(1, k.count("/") + 1)
        }
        for key, item in self.items.items():
            item.setCheckState(
                0,
                Qt.Checked
                if self.active(key)
                else Qt.PartiallyChecked
                if key in parents
                else Qt.Unchecked,
            )
        self.tree.blockSignals(prev)
        self.filter()

    def set_all(self, on):
        self.all.blockSignals(True)
        self.all.setChecked(on)
        self.all.blockSignals(False)
        self.chosen.clear()
        self.refresh()

    def toggle(self, item, col):
        key = item.data(0, Qt.UserRole)
        on = item.checkState(0) == Qt.Checked
        if self.all.isChecked():
            self.all.blockSignals(True)
            self.all.setChecked(False)
            self.all.blockSignals(False)
            self.chosen = set(self.folders)
        parts = key.split("/")
        for i in range(1, len(parts)):
            k = "/".join(parts[:i])
            if k in self.chosen:
                self.chosen.remove(k)
                self.chosen.update(x for x in self.items if x.rpartition("/")[0] == k)
        self.chosen = {k for k in self.chosen if k != key and not k.startswith(key + "/")}
        if on:
            self.chosen.add(key)
        self.refresh()

    def children(self, key, names):
        item = self.items.get(key)
        if not item:
            return
        prev = self.tree.blockSignals(True)
        for child in sorted(set(names), key=str.casefold):
            if child not in self.items and child.rpartition("/")[0] == key:
                self.insert(item, child)
        self.tree.blockSignals(prev)
        self.refresh()

    def load(self, item):
        key = item.data(0, Qt.UserRole)
        if key in self.loaded:
            return
        self.loaded.add(key)
        names = set(self.known.get(key, ()))
        try:
            if roots.root_key(key) and roots.root_key(key) not in self.initial["items"]:
                names.update(roots.pending_children(key, self.pairs))
            else:
                names.update(c.subfolders(key))
        except (OSError, ValueError):
            pass
        self.children(key, names)
        if c.OTHER in self.info and (
            not roots.root_key(key) or roots.root_key(key) in self.initial["items"]
        ):
            self.pending.append(key)
            QTimer.singleShot(0, self, self.next_children)

    def next_children(self):
        if self.work or not self.pending or not self.isVisible():
            return
        keys, self.pending = self.pending, []
        self.run("children", lambda session, _: other_children(session, keys))

    def add_folder(self):
        dialog = AddFolder(self, self.info)
        if not dialog.exec():
            return
        self.add_pair(dialog.entry)

    def add_pair(self, entry):
        key = roots.key_for(entry)
        self.pairs[key] = entry
        if not self.all.isChecked():
            self.chosen.add(key)
        self.render()
        if self.items[key].isHidden():
            self.clear_filters()
        self.tree.setCurrentItem(self.items[key])
        self.message.setText("点击确定保存，暂不传输文件")

    def remove_folder(self):
        item = self.tree.currentItem()
        key = item.data(0, Qt.UserRole) if item else ""
        if key not in self.pairs:
            return
        del self.pairs[key]
        self.chosen = {k for k in self.chosen if k.split("/")[0] != key}
        self.render()
        self.message.setText("点击确定解除关联，两端文件保留")

    def fetch(self):
        if self.isVisible() and not self.work:
            self.run("fetch", inspect_folders)

    def run(self, kind, fn):
        from cx_dialog import Work

        self.job = kind
        self.message.setText(
            {"save": "正在保存目录…", "fetch": "正在读取两端目录…", "children": "正在读取子目录…"}[
                kind
            ]
        )
        self.work = Work(fn)
        self.work.setParent(QApplication.instance())
        QApplication.instance().aboutToQuit.connect(self.work.wait)
        self.work.result.connect(self.done_work)
        self.update_controls()
        self.work.start()

    def update_controls(self):
        self.cancel.setEnabled(not self.work or self.job != "save")
        for b in (self.save, self.reload, self.add, self.tree):
            b.setEnabled(not self.work)
        self.filter()

    def done_work(self, result):
        data, error = result
        self.work.wait()
        self.work.deleteLater()
        self.work = None
        if not error and self.job == "save":
            self.accept()
            return
        if not error and self.job == "fetch":
            added = {k: v for k, v in self.pairs.items() if k not in self.initial["items"]}
            removed = self.initial["items"].keys() - self.pairs.keys()
            self.info = data
            if c.OTHER in data:
                self.cached = {
                    k: v
                    for k, v in data[c.OTHER].items()
                    if k in ("desktop", "home", "folders", "calendar")
                }
                self.win.prefs["peer_directory_list"] = self.cached
            self.initial = merge_info(data)
            self.pairs = {k: v for k, v in self.initial["items"].items() if k not in removed}
            self.pairs.update(added)
            self.render()
        if not error and self.job == "children":
            for key, children in data.items():
                self.children(key, children)
        self.update_controls()
        self.message.setText(
            error or ("已读取两端目录" if len(self.info) == 2 else "对端离线 · 下次扫描时核对")
        )
        self.message.setToolTip(error or "")
        if error and self.job == "save":
            QMessageBox.warning(self, "目录未保存", error)
        self.next_children()

    def submit(self):
        if self.work:
            return
        if not self.all.isChecked() and not self.chosen:
            QMessageBox.information(self, "选择范围", "请至少勾选一个目录。")
            return
        if self.pairs == self.initial["items"] and all(
            v["config"] == self.initial for v in self.info.values()
        ):
            self.accept()
            return
        if c.OTHER not in self.info and self.win.online is False:
            from contextlib import closing

            from link import Local

            try:
                with closing(c.lock()):
                    roots.reconcile({c.SIDE: Local()}, self.initial, self.pairs)
            except (OSError, ValueError, RuntimeError) as exc:
                QMessageBox.warning(self, "无法保存", str(exc))
                return
            self.accept()
            return
        self.run("save", lambda s, _: roots.reconcile(s.nodes, self.initial, self.pairs))

    def reject(self):
        if self.work:
            if self.job == "save":
                return
            self.work.result.disconnect(self.done_work)
            self.work.finished.connect(self.work.deleteLater)
        super().reject()

    def closeEvent(self, event):
        if self.work and self.job == "save":
            event.ignore()
        else:
            super().closeEvent(event)


def other_children(session, keys):
    if c.OTHER not in session.nodes:
        return {}
    peer = session.nodes[c.OTHER]
    return {key: peer.subfolders(key) for key in keys}
