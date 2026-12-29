"""Use one explicit decision for the whole plan, including every permanent deletion."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from appearance import set_details, tone


class DeleteReview(QDialog):
    def __init__(self, parent, title, question, message, details, deletes):
        super().__init__(parent)
        self.setWindowTitle(title)
        lines = message.count("\n") + len(deletes)
        self.resize(685, min(520, (315 if deletes else 220) + 22 * lines))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 19, 22, 18)
        layout.setSpacing(10)

        def text(value, style=""):
            widget = QLabel()
            widget.setTextFormat(Qt.PlainText)
            widget.setWordWrap(True)
            widget.setText(value)
            widget.setStyleSheet(style)
            layout.addWidget(widget)

        text(question, "font-size:17px;font-weight:700")
        if deletes:
            heading = getattr(deletes, "heading", f"永久删除 {len(deletes)} 个文件")
            text(
                heading + "\n不进回收站，无法撤销",
                f"color:#{tone(5)[0]};background:#{tone(5)[1]};border-radius:9px;padding:10px;font-weight:700",
            )
            self.paths = QPlainTextEdit("\n".join(deletes))
            self.paths.setAccessibleName("永久删除清单")
            self.paths.setReadOnly(True)
            dark = QApplication.instance().property("twDark")
            fg, bg = tone(5) if dark else ("aa1924", "ffffff")
            self.paths.setStyleSheet(
                f"color:#{fg};background:#{bg};border:1px solid #{tone(5)[0]};"
                "border-radius:7px;padding:5px"
            )
            self.paths.setMinimumHeight(68)
            layout.addWidget(self.paths, 1)
        if message:
            if len(message) > 280 or message.count("\n") > 5:
                summary = QPlainTextEdit(message)
                summary.setReadOnly(True)
                summary.setAccessibleName("本次操作和覆盖提醒")
                summary.setStyleSheet("QPlainTextEdit { padding:5px; }")
                summary.setMinimumHeight(98)
                layout.addWidget(summary, 2)
            else:
                text(message)
        if details:
            self.info = QPlainTextEdit("\n".join(details))
            self.info.setReadOnly(True)
            self.info.setMaximumHeight(150)
            self.info.hide()
            layout.addWidget(self.info)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        if details:
            button = QPushButton("同步详情")
            button.setAutoDefault(False)
            button.setCheckable(True)
            button.toggled.connect(self.info.setVisible)
            actions.addWidget(button)
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        cancel.setDefault(True)
        actions.addWidget(cancel)
        if deletes:
            subject = getattr(deletes, "subject", f"{len(deletes)} 个文件")
            confirm = QPushButton(f"确认同步并永久删除 {subject}")
            confirm.setStyleSheet(
                "QPushButton{background:#bd252c;color:white;border-radius:6px;"
                "padding:8px 15px;font-weight:600}QPushButton:hover{background:#a41822}"
                "QPushButton:focus{border:2px solid #fa9c99}"
            )
        else:
            confirm = QPushButton("确认同步")
            confirm.setObjectName("primary")
        confirm.setAutoDefault(False)
        confirm.setCursor(Qt.PointingHandCursor)
        confirm.clicked.connect(self.accept)
        actions.addWidget(confirm)
        cancel.setFocus()


def confirm_sync(parent, title, question, message, details, deletes, warning=False):
    if deletes or len(message) > 280 or message.count("\n") > 5:
        dialog = DeleteReview(parent, title, question, message, details, deletes)
        try:
            return dialog.exec() == QDialog.Accepted
        finally:
            dialog.deleteLater()
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.PlainText)
    if warning:
        box.setIcon(QMessageBox.Warning)
    box.setText(question)
    box.setInformativeText(message)
    if details:
        set_details(box, "\n".join(details))
    ok = box.addButton("确认同步", QMessageBox.AcceptRole)
    box.setDefaultButton(box.addButton("取消", QMessageBox.RejectRole))
    box.exec()
    return box.clickedButton() == ok
