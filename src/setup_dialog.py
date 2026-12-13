from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from settings import save_config


def configure(file, current):
    dlg = QDialog()
    dlg.setWindowTitle("TwinSync · 配置两台电脑")
    dlg.resize(540, 410)
    layout = QVBoxLayout(dlg)
    note = QLabel("两台电脑各设置一次，分别选择不同的角色。请先确认能通过 SSH 免交互连接对方。")
    note.setWordWrap(True)
    layout.addWidget(note)
    form = QFormLayout()
    layout.addLayout(form)
    side = QComboBox()
    side.addItem("台式机", "desktop")
    side.addItem("笔记本", "laptop")
    side.setCurrentIndex(1 if current.get("side") == "laptop" else 0)
    peer = QLineEdit(current.get("peer", ""))
    peer.setPlaceholderText("另一台电脑的 SSH 别名或 IPv4 地址")
    folder = QLineEdit(current.get("remote_dir", ""))
    folder.setPlaceholderText("两边安装路径相同时留空")
    form.addRow("本机角色", side)
    form.addRow("连接到", peer)
    form.addRow("对端 TwinSync 目录", folder)
    layout.addWidget(QLabel("Git 仓库（选填） · 两边填写相同的目录和仓库地址"))
    repos = QPlainTextEdit()
    repos.setPlaceholderText("每行一个，例如\nnotes = github.com/owner/notes")
    repos.setPlainText("\n".join(f"{k} = {v}" for k, v in current.get("repos", {}).items()))
    layout.addWidget(repos)
    note = QLabel("留空只同步普通文件，未登记的 Git 仓库将被跳过。配置保存在本机的 config.json。")
    note.setWordWrap(True)
    layout.addWidget(note)
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Save).setText("保存")
    buttons.button(QDialogButtonBox.Cancel).setText("取消")
    layout.addWidget(buttons)

    def save():
        entries = {}
        try:
            for line in repos.toPlainText().splitlines():
                if not line.strip():
                    continue
                key, sep, value = line.partition("=")
                if not sep or key.strip() in entries:
                    raise ValueError("请检查仓库格式和重复目录")
                entries[key.strip()] = value.strip()
            data = {
                **current,
                "side": side.currentData(),
                "peer": peer.text().strip(),
                "remote_dir": folder.text().strip(),
                "repos": entries,
            }
            save_config(file, data)
        except (ValueError, OSError) as error:
            QMessageBox.warning(dlg, "无法保存", str(error))
            return
        dlg.accept()

    buttons.accepted.connect(save)
    buttons.rejected.connect(dlg.reject)
    return dlg.exec() == QDialog.Accepted
