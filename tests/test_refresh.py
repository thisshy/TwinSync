import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtWidgets import QApplication

from main import Window


def snapshot(names=(), conflicts=()):
    meta = ["a" * 64, 120, 1700000000000000000]
    desktop = {k: meta for k in list(names) + list(conflicts)}
    laptop = {k: ["b" * 64, 110, 1690000000000000000] for k in conflicts}
    return dict(
        folders=["X"],
        selected=["X"],
        mode="files",
        online=True,
        errors=[],
        files={"desktop": desktop, "laptop": laptop},
        ops=[(k, "desktop") for k in names],
        conf=list(conflicts),
        equal={},
        deleted=[],
        git={},
        dirs=[],
    )


class Refresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("main.c.folders", return_value=["X"]))
        self.enterContext(patch("main.read_prefs", return_value={}))
        self.enterContext(patch("main.write_prefs"))
        self.enterContext(patch("main.c.history", return_value=""))
        self.window = Window()
        self.addCleanup(self.window.close)
        self.window.keys.setChecked(True)
        self.window.mode.setCurrentIndex(2)
        self.window.selection = ["X"]
        self.session = self.enterContext(patch("main.Session")).return_value.__enter__.return_value

    def run_operation(self, old, new, failed=None, resolve=False):
        w = self.window
        w.display(old)
        if isinstance(new, Exception):
            self.session.scan.side_effect = new
        else:
            self.session.scan.return_value = new
        report = (["文件传输 2 项"], failed or [])
        self.session.apply.return_value = report
        self.session.resolve.return_value = report
        action = (lambda s: s.resolve(old, {})) if resolve else (lambda s: s.apply(old, True))
        w.run_action(old, action, not resolve)
        deadline = time.monotonic() + 5
        while w.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertFalse(w.busy)
        self.session.scan.assert_called_once_with("files", ["X"], True, not resolve)
        self.assertIn("文件传输 2 项", w.info.toPlainText())

    def test_transfer_clears_both_rows(self):
        w = self.window
        self.run_operation(snapshot(["file.pdf", "file.bbl"]), snapshot())
        self.assertEqual(w.files.rowCount(), 0)
        self.assertEqual(w.tabs.tabText(1), "文件  0")
        self.assertIn("已对齐", w.status.text())
        self.assertFalse(w.go.isEnabled())

    def test_refresh_shows_new_files(self):
        w = self.window
        self.run_operation(snapshot(["first.pdf"]), snapshot(["next.pdf"]), ["first.pdf"])
        self.assertEqual(w.files.item(0, 1).text().strip(), "next.pdf")
        self.assertIn("未完成 · first.pdf", w.info.toPlainText())
        self.assertTrue(w.go.isEnabled())

    def test_remaining_conflicts_only(self):
        w = self.window
        self.run_operation(snapshot([], ["a.png", "b.png"]), snapshot([], ["b.png"]), resolve=True)
        self.assertEqual(w.conf.rowCount(), 1)
        self.assertEqual(list(w.picks), ["b.png"])
        self.assertEqual(w.tabs.currentIndex(), 2)
        self.assertFalse(w.fix.isEnabled())

    def test_connection_error_is_not_success(self):
        w = self.window
        self.run_operation(snapshot(["a.png"]), ConnectionError("offline"))
        self.assertIn("自动刷新失败", w.status.text())
        self.assertIn("offline", w.info.toPlainText())
        self.assertEqual(w.files.rowCount(), 0)
        self.assertIsNone(w.plan)
        self.assertFalse(w.go.isEnabled())
