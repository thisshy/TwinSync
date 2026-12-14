"""Integration fixtures use temporary folders, in-memory GUI and simulated app exit."""

import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_codex import fixture, jobs, seed
from test_refresh import snapshot
from test_sync import Sandbox

import core as c
import cx_chats
import handoff
import journal
import network_info
import sync
from cx_dialog import CodexDialog
from main import Window


class SwitchTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.d = root / "D"
        self.l = root / "L"
        self.s = sync.Session(lambda msg: None)
        self.s.nodes = {}
        self.launch = {}
        for key, path in [("desktop", self.d), ("laptop", self.l)]:
            (path / "项目资料").mkdir(parents=True)
            n = Sandbox(path)
            n._store = fixture(path / ".codex")
            self.launch[key] = n.reopen_codex = Mock(return_value="已打开")
            self.s.nodes[key] = n
        self.s.hub = "desktop"
        self.enterContext(patch.object(c, "ROOT", self.d))
        self.enterContext(patch.object(c, "STATE", root))
        self.enterContext(patch.object(c, "REPOS", {}))
        self.enterContext(
            patch.object(sync, "ThreadPoolExecutor", lambda count: ThreadPoolExecutor(1))
        )
        self.enterContext(patch.object(cx_chats, "running", return_value=False))
        self.event = threading.Event()
        self.notice = Mock()

    def preview(self):
        return handoff.preview(self.s, ["项目资料"], ["chats", "rules"])

    def run_switch(self, p, actions=None, wait=True, reopen=False):
        return handoff.execute(
            self.s, p, jobs(p["codex"]), actions or {}, wait, reopen, self.event, self.notice
        )

    def test_switch_auto_review_and_one_history(self):
        (self.d / "项目资料/a.txt").write_text("hi")
        (self.l / "项目资料/b.txt").write_text("bye")
        for h in (self.d, self.l):
            (h / "项目资料/choice.txt").write_text(h.name)
        seed(self.d / ".codex", project=True)
        p = self.preview()
        self.assertEqual(handoff.counts(p["ordinary"]), (2, 0, 1))
        self.s.nodes["laptop"].cx_busy = Mock(side_effect=[True, False, False, False])
        self.event = Mock()
        self.event.is_set.return_value = False
        self.event.wait.return_value = False
        r = self.run_switch(p, {"项目资料/choice.txt": "desktop"}, reopen=True)
        self.assertFalse(r["errors"], r["errors"])
        self.assertIn("已就绪", handoff.report(r))
        self.assertIn("请完全退出", self.notice.call_args_list[0].args[0])
        self.assertEqual((self.d / "项目资料/b.txt").read_text(), "bye")
        self.assertEqual((self.l / "项目资料/choice.txt").read_text(), "D")
        self.assertEqual((self.l / "项目资料/a.txt").read_text(), "hi")
        self.assertEqual(len(journal.runs()), 1)
        self.launch[c.OTHER].assert_called_once()
        self.launch[c.SIDE].assert_not_called()

    def test_cancel_during_wait(self):
        seed(self.d / ".codex")
        (self.d / "项目资料/x").write_text("x")
        p = self.preview()
        self.s.nodes["laptop"].cx_busy = Mock(return_value=True)
        self.notice.side_effect = lambda _: self.event.set()
        with self.assertRaises(handoff.Cancelled):
            self.run_switch(p, reopen=True)
        self.assertFalse((self.l / "项目资料/x").exists())
        self.launch[c.OTHER].assert_not_called()
        self.assertFalse(journal.runs())

    def test_no_wait(self):
        seed(self.d / ".codex")
        p = self.preview()
        self.s.nodes["laptop"].cx_busy = Mock(return_value=True)
        with self.assertRaisesRegex(ValueError, "请先完全退出"):
            self.run_switch(p, wait=False)

    def test_wait_does_not_approve_late_changes(self):
        seed(self.d / ".codex")
        f = self.d / ".codex/AGENTS.md"
        f.write_text("v1")
        p = self.preview()
        self.s.nodes["laptop"].cx_busy = Mock(side_effect=[True, False, False])
        self.notice.side_effect = lambda _: f.write_text("v2")
        self.event = Mock()
        self.event.wait.return_value = False
        self.event.is_set.return_value = False
        with self.assertRaisesRegex(ValueError, "等待期间"):
            self.run_switch(p)
        self.assertFalse((self.l / ".codex/AGENTS.md").exists())

    def test_after_error_does_not_reopen(self):
        (self.d / "项目资料/a").write_text("x")
        p = self.preview()
        with patch.object(self.s, "apply", return_value=([], ["模拟失败"])):
            result = self.run_switch(p, reopen=True)
        self.assertIn("未完成", handoff.report(result))
        self.assertTrue(result["after"])
        self.launch[c.OTHER].assert_not_called()

    def test_skip_is_not_ready(self):
        for h in (self.d, self.l):
            (h / "项目资料/conflict.txt").write_text(h.name)
        p = self.preview()
        self.assertIn("冲突", handoff.report(self.run_switch(p)))

    def test_single_codex_only_reopens_previous(self):
        seed(self.d / ".codex")
        p = handoff.preview(self.s, None, ["chats"])
        p["codex"]["running"] = ["笔记本"]
        result = self.run_switch(p, reopen=True)
        self.assertFalse(result["errors"])
        self.assertEqual(result["done"], 1)
        self.launch["desktop"].assert_not_called()
        self.launch["laptop"].assert_called_once()

    def test_routes_and_rate(self):
        for line, value in [
            ("pong via DERP(sin) in 44.5ms", "中继  44.5 ms"),
            ("pong via peer-relay(test) in 7ms", "中继  7 ms"),
            ("pong via [::1]:124 in 1ms", "直连  1 ms"),
            ("pong via DERP(hkg) in 82ms\npong via 192.0.2.1:998 in 3ms", "直连  3 ms"),
            ("timeout", ""),
        ]:
            self.assertEqual(network_info.route(line), value)
        with patch("network_info.time.monotonic", side_effect=[0, 1, 2, 6]):
            rate = network_info.Rate()
            self.assertEqual(rate.add(10), 10)
            self.assertEqual(rate.add(20), 15)
            self.assertEqual(rate.add(40), 10)


class InteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("main.read_prefs", return_value={"last": "demo"}))
        self.enterContext(patch("main.write_prefs"))
        self.enterContext(patch("main.c.folders", return_value=[]))
        self.win = Window()
        self.addCleanup(self.win.close)

    def test_conflict_checkbox_controls_execution(self):
        w = self.win
        w.display(snapshot([], ["a", "b"]))
        w.conf.item(1, 0).setCheckState(Qt.Checked)
        self.assertEqual(w.choices(), {})
        w.batch.setCurrentIndex(w.batch.findData("desktop"))
        w.assign()
        self.assertEqual(w.choices(), {"b": "desktop"})
        w.conf.item(1, 0).setCheckState(Qt.Unchecked)
        self.assertEqual(w.choices(), {})
        self.assertFalse(w.fix.isEnabled())
        w.picks["a"].setCurrentIndex(w.picks["a"].findData("laptop"))
        self.assertEqual(w.choices(), {"a": "laptop"})
        w.check_conflicts(True)
        self.assertTrue(w.select_conf.isChecked())
        self.assertEqual(w.choices(), {"a": "laptop", "b": "desktop"})
        w.check_conflicts(False)
        self.assertEqual(w.choices(), {})

    def test_close_codex_dialog(self):
        dialog = CodexDialog(self.win)
        self.addCleanup(dialog.close)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.show()
        self.assertTrue(dialog.isVisible())
        dialog.close_button.click()
        self.assertFalse(dialog.isVisible())

    def test_review_intro_and_cancel(self):
        with patch("cx_dialog.QTimer.singleShot") as timer:
            dialog = CodexDialog(self.win, True)
            timer.assert_called_once()
        self.addCleanup(dialog.close)
        desktop = snapshot(["a"], ["b"])
        plan = dict(rows=[], counts=[0, 0], projects=[], running=[], flags=[])
        dialog.show_plan(dict(ordinary=desktop, codex=plan, error="", scope=[]))
        self.assertTrue(dialog.go.isEnabled())
        self.assertFalse(dialog.desktop.actions())
        dialog.set_busy(True)
        dialog.waiting("模拟等待")
        dialog.cancel_wait()
        self.assertTrue(dialog.cancel.is_set())
        dialog.set_busy(False)
