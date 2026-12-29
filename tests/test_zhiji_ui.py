"""Exercise the manual UI with synthetic sessions and no device or data access."""

import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTreeWidget
from test_refresh import snapshot

import zhiji_ui as ui
from folder_ui import Scopes
from main import Window


def plan(**values):
    changes = values.get("changes", {"thread:t": {"desktop": ["x", 0], "laptop": None}})
    return {
        "route": "test",
        "changes": changes,
        "views": {side: {"groups": {"a": "b"}} for side in ui.SIDES},
        "directions": {side: ui.zj.breakdown(changes, side) for side in ui.SIDES},
        "issues": {},
        **values,
    }


class ZhijiUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.zj = ui.zj
        self.enterContext(patch.object(self.zj, "preview"))
        self.enterContext(patch.object(self.zj, "apply"))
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
        self.assertFalse(any(b.isEnabled() for b in d.buttons.values()))
        self.assertFalse(d.check.isEnabled())
        self.assertTrue(d.work.wait(3000))
        self.app.processEvents()
        self.assertIsNone(d.work)

    def test_preview_and_cancel_do_not_write(self):
        data = plan()
        d = self.open_dialog(data)
        self.assertEqual(d.stats["desktop"][0].text(), "1 段")
        self.assertEqual(d.stats["laptop"][-1].text(), "1 项")
        d.check.click()
        self.finish()
        with patch.object(ui, "confirm_overwrite", return_value=False) as confirm:
            d.buttons["laptop"].click()
            confirm.assert_called_once_with(d, "laptop", data)
        self.zj.apply.assert_not_called()
        self.zj.apply.return_value = plan(changes={}, completed="desktop")
        with patch.object(ui, "confirm_overwrite", return_value=True):
            d.buttons["desktop"].click()
            d.buttons["laptop"].click()
            self.finish()
        self.zj.apply.assert_called_once_with(self.session, data, "desktop")
        self.assertIn("台式机 → 笔记本", d.status.text())
        self.assertFalse(any(b.isEnabled() for b in d.buttons.values()))

    def test_confirmation_names_target_and_defaults_to_cancel(self):
        dialog = ui.OverwriteDialog(None, "laptop", plan()["directions"]["laptop"], True)
        self.addCleanup(dialog.close)
        self.assertTrue(any("清空" in x.text() for x in dialog.findChildren(QLabel)))
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        self.assertTrue(buttons["取消"].isDefault())
        clear = buttons["清空台式机的 1 项知己记录"]
        self.assertFalse(clear.autoDefault())
        self.assertEqual(clear.objectName(), "danger")

    def test_empty_source_preview_names_target_and_count(self):
        data = plan()
        data["views"]["laptop"]["groups"].clear()
        dialog = self.open_dialog(data)
        self.assertEqual(dialog.buttons["laptop"].text(), "预览覆盖台式机")
        self.assertEqual(dialog.buttons["desktop"].text(), "预览覆盖笔记本")
        self.assertIn("清空台式机全部 1 项", dialog.status.text())
        self.zj.apply.assert_not_called()

    def test_only_markers_does_not_say_clear(self):
        summary = plan(changes={"thread:t": {"desktop": ["x", 1], "laptop": None}})
        dialog = ui.OverwriteDialog(None, "laptop", summary["directions"]["laptop"], True)
        self.addCleanup(dialog.close)
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        self.assertFalse(buttons["确认覆盖台式机"].autoDefault())

    def test_issue_and_error_require_a_new_preview(self):
        d = self.open_dialog(plan(issues={"laptop": "未连接"}))
        self.assertIn("未连接", d.status.text())
        self.assertFalse(any(b.isEnabled() for b in d.buttons.values()))
        self.zj.preview.return_value = plan()
        d.check.click()
        self.finish()
        self.zj.apply.side_effect = RuntimeError("重新检查")
        with patch.object(ui, "confirm_overwrite", return_value=True):
            d.buttons["laptop"].click()
            self.finish()
        self.assertIsNone(d.plan)
        self.assertFalse(any(b.isEnabled() for b in d.buttons.values()))
        self.assertTrue(d.check.isEnabled())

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
