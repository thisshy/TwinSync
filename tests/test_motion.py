"""Exercise presentation and input using only synthetic plans and hidden windows."""

import sys
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QAbstractAnimation, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_refresh import snapshot

from dialogs import Settings
from main import Window
from motion import Dissolve, Transition, dissolve
from visuals import Deck


class Motion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("main.c.folders", return_value=["X"]))
        self.enterContext(patch("main.c.REPOS", {}))
        self.enterContext(patch("main.c.history", return_value=""))
        self.enterContext(patch("main.read_prefs", return_value={}))
        self.enterContext(patch("main.write_prefs"))
        self.session = self.enterContext(patch("main.Session"))
        w = self.win = Window()
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.resize(955, 630)
        w.show()
        self.app.processEvents()

    def layers(self):
        return [o for o in self.win.findChildren(Transition) if o.isVisible()]

    def test_switch_theme_preserves_all_choices_and_filters(self):
        w = self.win
        plan = dict(snapshot(["X/a.pdf", "X/b.pdf"], ["X/c.pdf"]), base={})
        w.display(plan)
        w.files.select_rows([1], False)
        w.search.setText("a.pdf")
        pick = w.picks["X/c.pdf"]
        pick.setCurrentIndex(pick.findData("desktop"))
        before = w.selected_plan(), w.choices(), w.files.filters
        w.toggle_theme()
        self.assertTrue(w.prefs["dark"])
        self.assertEqual([layer.mode for layer in self.layers()], ["mirror"])
        self.assertEqual(before, (w.selected_plan(), w.choices(), w.files.filters))
        self.assertFalse(w.files.isRowHidden(0))
        self.assertTrue(w.files.isRowHidden(1))
        w.toggle_theme()
        self.assertFalse(w.prefs["dark"])
        self.assertEqual(len(self.layers()), 1)
        QTest.keyClick(w.search, Qt.Key_End)
        self.assertFalse(self.layers())
        self.session.assert_not_called()

    def test_navigation_is_interruptible_and_keyboard_accessible(self):
        w = self.win
        w.set_online(True)
        card = next(c for c in w.findChildren(Deck) if c.accessibleName() == "待传输文件")
        QTest.keyClick(card, Qt.Key_Space)
        self.assertEqual(w.tabs.currentIndex(), 1)
        self.assertEqual([o.mode for o in self.layers()], ["fold"])
        QTest.mouseClick(w.search, Qt.LeftButton)
        self.assertFalse(self.layers())
        for index in (2, 3, 4, 0, 1):
            w.tabs.setCurrentIndex(index)
            self.app.processEvents()
            self.assertLessEqual(len(self.layers()), 1)
        w.resize(1110, 710)
        self.app.processEvents()
        self.assertFalse(self.layers())
        self.session.assert_not_called()

    def test_status_stops_at_rest_and_reduced_motion_keeps_progress(self):
        w = self.win
        stopped = QAbstractAnimation.Stopped
        self.assertNotEqual(w.badge.clock.state(), stopped)
        w.set_online(True)
        self.assertEqual(w.badge.clock.state(), stopped)
        self.assertEqual(w.overview.bridge.clock.state(), stopped)
        w.set_activity("正在复查")
        self.assertNotEqual(w.badge.clock.state(), stopped)
        w.set_activity("")
        self.assertEqual(w.badge.clock.state(), stopped)
        w.prefs["reduce_motion"] = True
        w.refresh_theme()
        dlg = Settings(w)
        self.assertTrue(dlg.reduce.isChecked())
        dlg.reject()
        w.set_online(None)
        w.set_activity("正在同步")
        self.assertEqual(w.badge.text(), "正在同步")
        self.assertEqual(w.badge.clock.state(), stopped)
        self.assertEqual(w.overview.bridge.clock.state(), stopped)
        w.bar.show()
        w.bar.setRange(0, 1000)
        w.bar.setValue(345)
        self.assertEqual(w.bar.value(), 345)
        self.assertEqual(w.bar.clock.state(), stopped)
        w.tabs.setCurrentIndex(2)
        w.toggle_theme()
        self.assertFalse(self.layers())
        count = len(w.findChildren(Dissolve))
        dissolve(w.badge)
        self.assertEqual(len(w.findChildren(Dissolve)), count)
        self.session.assert_not_called()

    def test_batch_choice_updates_once_and_skips_other_kinds(self):
        w = self.win
        keys = [f"X/{i}.pdf" for i in range(25)]
        plan = dict(snapshot([], keys), base={}, deleted=["X/remove.pdf"])
        plan["files"]["desktop"]["X/remove.pdf"] = ["e" * 64, 5, 100]
        w.display(plan)
        w.check_conflicts(True)
        w.batch.setCurrentIndex(w.batch.findData("desktop"))
        with patch.object(w, "count_choices", wraps=w.count_choices) as count:
            w.assign()
            count.assert_called_once()
        self.assertEqual(w.choices(), dict.fromkeys(keys, "desktop"))
        self.assertEqual(w.chosen_deletions(), [])
        self.session.assert_not_called()

    def test_transfer_percent_agrees_across_the_window(self):
        w = self.win
        w.report = None
        w.task = SimpleNamespace(cancel_event=Event())
        for sent, percent in ((489, "48%"), (999, "99%"), (1000, "100%")):
            w.transfer_progress((sent, 1000, 100))
            self.assertTrue(w.badge.text().endswith(percent))
            self.assertTrue(w.rate.text().startswith(percent))
            self.assertEqual(w.bar.value(), sent)
        w.task = None
        self.session.assert_not_called()

    def test_empty_state_leaves_table_and_checks_intact(self):
        w = self.win
        w.display(dict(snapshot(["X/paper.pdf"]), base={}))
        self.assertTrue(w.empty_files.isHidden())
        w.search.setText("unmatched")
        self.assertFalse(w.empty_files.isHidden())
        self.assertTrue(w.empty_files.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.assertEqual(len(w.checked()), 1)
        w.search.clear()
        self.assertTrue(w.empty_files.isHidden())
        self.assertEqual(w.files.rowCount(), 1)
        self.session.assert_not_called()
