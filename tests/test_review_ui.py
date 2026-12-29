"""Selection and review regressions. All metadata is synthetic."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_refresh import snapshot

from journal import Log
from main import Window
from preview_ui import FileReview, action_counts, report_text


class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("main.c.folders", return_value=["X"]))
        self.enterContext(patch("main.c.REPOS", {"Lab": "example/Lab"}))
        self.enterContext(patch("main.c.history", return_value=""))
        self.enterContext(
            patch("main.read_prefs", return_value={"reduce_motion": True})
        )
        self.enterContext(patch("main.write_prefs"))
        self.enterContext(patch("main.Session"))
        self.w = Window()
        self.w.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.w.close)

    def test_hidden_selection_rescan_and_scope(self):
        w = self.w
        p = dict(snapshot(["X/a.txt", "X/b.txt", "Y/d.txt"]), base={})
        w.display(p)
        w.regroup(True)
        w.search.setText("X/")
        self.assertEqual(w.files.hidden_count, 1)
        dlg = FileReview(w, w.files)
        self.assertIn("Y/d.txt", dlg.model.item(0).text())
        dlg.model.item(0).setCheckState(Qt.Unchecked)
        dlg.reject()
        self.assertEqual(len(w.checked()), 3)
        w.tick_visible(False)
        w.only_matches.click()
        self.assertEqual(w.selected_plan()["ops"], p["ops"][:2])
        w.files.sort_by(1)
        w.capture_checks()
        w.display(p)
        self.assertEqual(w.selected_plan()["ops"], p["ops"][:2])
        self.assertEqual(w.metrics[0].text(), "2")
        w.search.clear()
        w.fold_all()
        self.assertEqual(w.files.hidden_count, 2)
        self.assertFalse(w.clear_hidden.isEnabled())
        w.fold_all()
        self.assertEqual(w.files.hidden_count, 0)

    def test_large_conflicts_route_directly_to_review(self):
        w = self.w
        p = dict(snapshot(["X/a"], [f"X/{i}" for i in range(300)]), base={})
        w.display(p)
        self.assertFalse(any(w.picks.values()))
        w.conf.choose(0, "desktop")
        self.assertEqual(w.go.text(), "先处理 1 项")
        self.assertEqual(w.metrics[3].text(), "299")
        with (
            patch("main.confirm_sync", return_value=False) as ask,
            patch.object(w, "run_action") as run,
        ):
            w.go.click()
            self.assertIn("冲突", ask.call_args.args[1])
            run.assert_not_called()
        self.assertEqual(w.conf.ensure_picker(0).currentData(), "desktop")
        self.assertEqual(len(w.selected_plan()["ops"]), 1)

    def test_only_confirmed_scope_displays_check(self):
        w = self.w
        w.set_online(True)
        self.assertFalse(w.overview.bridge.verified)
        w.display(dict(snapshot(["X/a"]), base={}))
        w.tick_visible(False)
        self.assertFalse(w.overview.bridge.verified)
        w.display(dict(snapshot(), base={}))
        self.assertTrue(w.overview.bridge.verified)
        w.reset()
        self.assertFalse(w.overview.bridge.verified)

    def test_offline_repo_and_search(self):
        w = self.w
        part = dict(
            head="abc",
            ref="abc",
            changes={"a.txt": "new", "b.txt": "deleted"},
            added=["a.txt"],
            secrets=["private.env"],
        )
        w.display(
            dict(snapshot(), mode="git", online=False, git={"Lab": {"desktop": part}})
        )
        self.assertEqual(w.go.text(), "同步本机 Git")
        text = w.repo_pane.detail.toPlainText()
        self.assertIn("新增", text)
        self.assertIn("删除", text)
        self.assertNotIn("private.env", text)
        w.repo_pane.link.click()
        self.assertEqual(w.records.search.text(), "Lab")
        self.assertIn("a.txt", w.info.toPlainText())

    def test_log_counts_do_not_double_count_git_or_copies(self):
        log = Log("test")
        log.add("文件复制", "a")
        log.add("Git 仓库", "Lab")
        log.add("Git 提交", "Lab/a")
        log.add("文件复制", "b", "", "失败")
        self.assertEqual(
            report_text(action_counts(log), [], ["b"]), "2 项成功   ·   1 项未完成"
        )
