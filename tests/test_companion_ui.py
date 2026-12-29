# Exercise secondary dialogs with synthetic data and no live connections.

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QWidget

import core as c
import folder_roots as roots
import journal
import qingli_phone_ui as phone
import qingli_ui as calendar
from dialogs import Settings
from folder_ui import AddFolder, Scopes
from journal_ui import HistoryDialog

D, L = "desktop", "laptop"


class CompanionUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.win = QWidget()
        self.win.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.win.close)
        self.win.prefs = {}
        self.win.keys = QCheckBox()
        self.win.online = False
        self.win.folders = self.win.known_dirs = []
        self.win.selection = ["资料"]
        self.enterContext(patch.object(c, "SIDE", D))
        self.enterContext(patch.object(c, "OTHER", L))
        self.enterContext(patch.object(c, "REPOS", {}))
        self.enterContext(
            patch("cx_dialog.Session", side_effect=AssertionError("unexpected session"))
        )

    def scopes(self):
        self.entry = roots.mapping("归档", r"D:\Work\Archive", r"E:\Study\Archive")
        self.key = roots.key_for(self.entry)
        config = {"items": {self.key: self.entry}, "removed": []}
        info = {
            D: dict(config=config, folders=[".", "资料", "独有"], present=[self.key]),
            L: dict(config=config, folders=[".", "资料"], present=[]),
        }
        with patch.object(roots, "scope_info", return_value=info[D]):
            dialog = Scopes(self.win)
        dialog.info = info
        dialog.render()
        return dialog

    def test_folder_filters_keep_selections_and_visible_paths(self):
        dialog = self.scopes()
        dialog.single.setChecked(True)
        self.assertTrue(dialog.items["资料"].isHidden())
        self.assertFalse(dialog.items["独有"].isHidden())
        self.assertFalse(dialog.clear.isEnabled())
        dialog.custom.setChecked(True)
        self.assertTrue(dialog.items["独有"].isHidden())
        dialog.search.setText("e:/study")
        item = dialog.items[self.key]
        self.assertFalse(item.isHidden())
        item.setCheckState(0, Qt.Checked)
        dialog.tree.setCurrentItem(item)
        self.assertIn("1 项被筛选隐藏", dialog.count.text())
        self.assertIn("文件均保留", dialog.detail.text())
        with patch("folder_ui.QApplication.clipboard") as clip:
            for side in (D, L):
                dialog.copy_buttons[side].click()
                clip.return_value.setText.assert_called_with(self.entry[side])
        dialog.search.setText("无匹配")
        self.assertFalse(dialog.remove.isEnabled())
        self.assertFalse(dialog.copy_buttons[D].isEnabled())
        dialog.clear_filters()
        self.assertEqual(dialog.chosen, {"资料", self.key})
        dialog.tree.setCurrentItem(item)
        dialog.remove.click()
        self.assertEqual(dialog.chosen, {"资料"})
        self.assertIn(self.key, dialog.initial["items"])

    def test_filter_when_all_checked_and_nested_selected(self):
        dialog = self.scopes()
        dialog.set_all(True)
        dialog.search.setText("归档")
        self.assertTrue(dialog.all.isChecked())
        self.assertFalse(dialog.all.isEnabled())
        dialog.items[self.key].setCheckState(0, Qt.Unchecked)
        self.assertEqual(dialog.chosen, set(dialog.folders) - {self.key})
        dialog.clear_filters()
        dialog.children("资料", ["资料/子目录", "资料/其它"])
        dialog.search.setText("子目录")
        self.assertFalse(dialog.items["资料"].isHidden())
        dialog.items["资料/子目录"].setCheckState(0, Qt.Unchecked)
        dialog.custom.setChecked(True)
        dialog.clear_filters()
        self.assertIn("资料/其它", dialog.chosen)
        self.assertNotIn("资料/子目录", dialog.chosen)

    def test_suggested_path_is_identified_and_custom_value_survives(self):
        dialog = AddFolder(self.win, {})
        dialog.paths[D].setText(r"X:\work")
        self.assertIn("自动填入，待核对", dialog.paths[L].accessibleDescription())
        dialog.paths[L].selectAll()
        dialog.paths[L].insert(r"Y:\docs")
        dialog.paths[D].setText(r"X:\more")
        self.assertIn("自定义", dialog.path_hint.text())
        self.assertEqual(dialog.paths[L].text(), r"Y:\docs")

    def test_settings_preserve_temporary_access(self):
        with patch.dict(c.CONFIG, allow_private_keys=True):
            for checked in (True, False):
                self.win.keys.setChecked(checked)
                dialog = Settings(self.win)
                self.assertTrue(dialog.keys.isHidden())
                self.assertEqual(dialog.keys.isChecked(), checked)
                dialog.advanced.click()
                self.assertFalse(dialog.keys.isHidden())
                dialog.advanced.click()
                self.assertTrue(dialog.keys.isHidden())
                self.assertEqual(dialog.keys.isChecked(), checked)
                dialog.reject()

    def test_calendar_choices_and_deletion(self):
        ann = calendar.ANNIVERSARY
        line = "<正文>\n2026-01-01\n日程 · 会议 · 不重复 · 准时提醒\n完成日期  无"
        details = {
            D: {"a": line, ann: "已清除纪念日", "b": "已删除日程"},
            L: {"a": line.replace("准时提醒", "不提醒"), ann: "2026-01-01", "b": line},
        }
        d = calendar.ReviewDialog(self.win, details)
        labels = [x.text() for x in d.findChildren(QLabel)]
        self.assertTrue(any("不同项  ·  提醒" in x for x in labels))
        self.assertIn("<正文>", labels)
        self.assertEqual(d.choices(), {})
        self.assertIn("待选择 3", d.progress.text())
        for key in (ann, "b"):
            self.assertIn("保留删除结果", d.groups[key].button(0).text())
            d.groups[key].button(0).click()
        self.assertFalse(d.accept_btn.isEnabled())
        d.groups["a"].button(1).click()
        self.assertTrue(d.accept_btn.isEnabled())
        self.assertEqual(d.choices(), {ann: D, "b": D, "a": L})

    def test_calendar_counts_without_loading_conflict_details(self):
        with patch.object(calendar.QingLiDialog, "preview"):
            d = calendar.QingLiDialog(self.win)
        d.work = Mock()
        d.comparing = False
        data = dict(
            route="test",
            conflicts={"test": [], calendar.ANNIVERSARY: []},
            pending={D: 2, L: 2},
            counts={"agenda": 2, "anniversary": 2},
            issues={},
        )
        d.show_result((data, ""))
        self.assertIn("2", d.go.text())
        for key in ("agenda", "anniversary"):
            self.assertIn("1 处冲突待确认", d.counters[key].text())

    def test_phone_results_and_reconnect_remain_manual(self):
        self.enterContext(
            patch.object(phone.PhoneIdentity, "local", return_value=Mock(device={"name": "demo"}))
        )
        self.enterContext(patch.object(phone.Store, "local"))
        ip = self.enterContext(patch.object(phone, "tailscale_ip", return_value=None))
        session = self.enterContext(patch.object(phone, "PhoneSession"))
        session.return_value.deadline = time.monotonic() + 300
        d = phone.PhonePanel(None)
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.show()
        self.addCleanup(d.close)
        self.addCleanup(d.stop)
        written = Mock()
        d.written.connect(written)
        d.begin()
        session.assert_not_called()
        self.assertIn("Tailscale", d.hint.text())
        ip.return_value = "test"
        d.toggle.click()
        self.assertEqual(d.state.text(), "等待手机同步")
        self.assertIn("剩余", d.countdown.text())
        old = d.generation
        d.event_received(old, "written")
        self.assertEqual(d.state.text(), "已接收手机更新")
        self.assertNotIn("立即同步", d.hint.text())
        written.assert_called_once()
        d.event_received(old, "expired")
        self.assertIn("到期", d.state.text())
        self.assertIn("授权仍保留", d.hint.text())
        self.assertEqual(d.toggle.text(), "重新连接")
        d.toggle.click()
        d.event_received(old, "written")
        self.assertEqual(written.call_count, 2)
        self.assertEqual(d.state.text(), "等待手机同步")

    def test_log_filter_pagination_copy_and_interrupted_runs(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(c, "STATE", Path(directory)))
        with journal.run("检查") as log:
            log.fail()
        with journal.run("同步") as log:
            log.add("文件", "已完成")
            log.add("文件", "记录一", status="跳过")
            log.add("文件", "记录二", status="失败")
        with journal.run("同步") as log:
            log.add("文件", "另一个", status="跳过")
        self.assertEqual(len(journal.runs(status="失败")), 2)
        self.assertEqual(len(journal.runs(status="跳过")), 2)
        self.assertFalse(journal.runs("已完成", "失败"))
        self.enterContext(patch("journal_ui.PAGE", 1))
        d = HistoryDialog(self.win)
        d.search.setText("记录")
        d.outcome.setCurrentText("失败或跳过")
        self.assertEqual(d.tree.topLevelItemCount(), 1)
        item = d.tree.topLevelItem(0)
        self.assertEqual(item.child(0).text(1), "跳过")
        d.activate(item.child(1), 0)
        d.tree.setCurrentItem(item.child(1))
        self.assertIn("重新扫描", d.guide.text())
        with patch("journal_ui.QApplication.clipboard") as clip:
            d.copy.click()
            self.assertIn("记录二", clip.return_value.setText.call_args.args[0])
        d.outcome.setCurrentText("跳过")
        self.assertEqual(d.tree.topLevelItem(0).childCount(), 1)
        self.assertIn("整次操作", d.count.text())

    def test_private_key_option_requires_explicit_config(self):
        self.win.keys.setChecked(True)
        with patch.dict(c.CONFIG, allow_private_keys=False):
            dialog = Settings(self.win)
            self.assertTrue(dialog.advanced.parentWidget().isHidden())
            self.assertFalse(dialog.keys.isChecked())
