"""Exercise the manual UI with synthetic sessions and no device or data access."""

import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QTreeWidget
from test_refresh import snapshot

import zhiji_ui as ui
from folder_ui import Scopes
from main import Window


def plan(**changes):
    return {
        "route": "test",
        "pending": {"desktop": 0, "laptop": 0},
        "counts": {},
        "conflicts": {},
        "issues": {},
        **changes,
    }


class ZhijiUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.zj = self.enterContext(patch.object(ui, "zj"))
        self.session = SimpleNamespace(route="test", nodes=dict.fromkeys(ui.SIDES))
        self.enterContext(patch("cx_dialog.Session", return_value=nullcontext(self.session)))

    def open_dialog(self, data):
        self.zj.preview.return_value = data
        d = self.dialog = ui.ZhijiDialog(None)
        self.addCleanup(d.close)
        self.zj.preview.assert_not_called()
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.show()
        self.finish()
        return d

    def finish(self):
        d = self.dialog
        self.assertFalse(d.go.isEnabled())
        self.assertFalse(d.check.isEnabled())
        self.assertTrue(d.work.wait(3000))
        self.app.processEvents()
        self.assertIsNone(d.work)

    def test_preview_only_until_sync(self):
        data = plan(pending={"desktop": 2, "laptop": 0}, counts={"对话": 2})
        d = self.open_dialog(data)
        self.assertIn("待接收 2", d.cards["desktop"].text())
        self.assertIn("2", d.counters["对话"].text())
        self.assertTrue(d.review.isHidden())
        d.check.click()
        self.finish()
        self.zj.apply.assert_not_called()
        self.zj.details.assert_not_called()
        self.zj.apply.return_value = plan(completed=2)
        d.go.click()
        d.go.click()
        self.finish()
        self.zj.apply.assert_called_once_with(self.session, data, {})
        self.assertIn("已合并 2", d.status.text())
        self.assertFalse(d.go.isEnabled())

    def test_conflicts_only_require_review_then_explicit_sync(self):
        conflicts = {"a": "回答", "b": "记忆"}
        data = plan(conflicts=conflicts)
        d = self.open_dialog(data)
        self.zj.details.assert_not_called()
        self.assertTrue(d.review.isVisible())
        self.assertFalse(d.go.isEnabled())
        private = "<b>synthetic</b>"
        self.zj.details.return_value = {s: dict.fromkeys(conflicts, private) for s in ui.SIDES}
        states = []

        def review(dialog):
            states.append([t.toPlainText() for t in dialog.findChildren(QPlainTextEdit)])
            states.append(dialog.choices())
            dialog.groups["a"].button(0).click()
            states.append(dialog.accept_btn.isEnabled())
            dialog.groups["b"].button(1).click()
            return dialog.accept_btn.isEnabled()

        with patch.object(ui.ReviewDialog, "exec", return_value=False):
            d.review.click()
            self.finish()
        self.assertFalse(d.go.isEnabled())
        self.zj.details.assert_called_once_with(self.session, data)
        with patch.object(ui.ReviewDialog, "exec", review):
            d.review.click()
            self.finish()
        self.assertEqual(states, [[private] * 4, {}, False])
        self.assertTrue(all(private not in t.text() for t in d.findChildren(QLabel)))
        self.zj.apply.assert_not_called()
        self.zj.apply.return_value = plan(completed=2)
        d.go.click()
        self.finish()
        self.zj.apply.assert_called_once_with(self.session, data, {"a": "desktop", "b": "laptop"})

    def test_issue_and_error_disable_writes_until_rechecked(self):
        d = self.open_dialog(plan(issues={"laptop": "未连接"}, pending={"desktop": 1}))
        self.assertIn("未连接", d.cards["laptop"].text())
        self.assertFalse(d.go.isEnabled())
        self.zj.preview.return_value = plan(pending={"desktop": 0, "laptop": 1})
        d.check.click()
        self.finish()
        self.zj.apply.side_effect = RuntimeError("重新检查")
        d.go.click()
        self.finish()
        self.assertIsNone(d.plan)
        self.assertFalse(d.go.isEnabled())
        self.assertTrue(d.check.isEnabled())
        d.check.click()
        self.finish()
        self.assertTrue(d.go.isEnabled())

    def test_separate_entry_and_read_only_folder_row(self):
        self.enterContext(patch("main.read_prefs", return_value={"last": ""}))
        self.enterContext(patch("main.write_prefs"))
        self.enterContext(patch("main.c.folders", return_value=[]))
        self.enterContext(patch("main.c.has_legacy_backups", return_value=True))
        w = Window()
        self.addCleanup(w.close)
        with (
            patch.object(ui, "ZhijiDialog") as dialog,
            patch("main.Task"),
            patch("main.CodexDialog") as codex,
            patch("main.confirm_sync", return_value=True),
            patch.object(w, "run_action") as run_action,
            patch.object(w, "check_connection"),
            patch.object(w, "uu_job") as boot,
        ):
            boot.stop.is_set.return_value = False
            boot.mapping.status = ""
            w.finish_boot()
            self.assertFalse(w.zhiji.isEnabled())
            w.zhiji.click()
            w.done((True, snapshot(["X/file.txt"])))
            w.go.click()
            run_action.assert_called_once()
            codex.return_value.changed_data = False
            w.switch.click()
            codex.assert_called_once_with(w, True)
            dialog.assert_not_called()
            self.zj.preview.assert_not_called()
            self.zj.apply.assert_not_called()
            original = w.plan
            self.assertIsNotNone(original)
            w.zhiji.click()
            dialog.assert_called_once_with(w)
            dialog.return_value.exec.assert_called_once()
            self.assertIs(w.plan, original)
            self.assertTrue(w.pulse.isActive())
        tree = QTreeWidget()
        tree.setColumnCount(4)
        info = {"desktop": {"zhiji": r"X:\test\data"}}
        Scopes.insert_apps(SimpleNamespace(tree=tree, info=info, cached={}))
        node = tree.findItems("知己", Qt.MatchContains)[0]
        self.assertEqual(node.text(1), info["desktop"]["zhiji"])
        self.assertEqual(node.text(2), r"D:\长期使用\知己\data")
        self.assertFalse(node.flags() & Qt.ItemIsUserCheckable)
        self.assertIsNone(node.data(0, Qt.UserRole))
