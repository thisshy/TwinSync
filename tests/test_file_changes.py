"""Run both sides on isolated Windows folders. Never contact a real peer."""

import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_sync import Sandbox

import core as c
import handoff
import sync


class FileChanges(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.d, self.l = root / "desktop", root / "laptop"
        for home in (self.d, self.l):
            (home / "docs").mkdir(parents=True)
        self.session = sync.Session(lambda _: None)
        self.session.nodes = {"desktop": Sandbox(self.d), "laptop": Sandbox(self.l)}
        self.enterContext(patch.object(c, "ROOT", self.d))
        self.enterContext(patch.object(c, "STATE", self.d / "state"))
        self.enterContext(patch.object(sync, "ThreadPoolExecutor", lambda _: ThreadPoolExecutor(1)))
        self.old = "docs/报告.docx"
        self.new = "docs/终稿.docx"
        for home in (self.d, self.l):
            (home / self.old).write_bytes(b"v1")
        self.apply(self.scan())

    def scan(self):
        return self.session.scan("files", ["docs"])

    def apply(self, plan):
        _, errors = self.session.apply(plan, False)
        self.assertFalse(errors)

    def test_rename_preserves_file_id_and_advances_base(self):
        inode = (self.l / self.old).stat().st_ino
        (self.d / self.old).rename(self.d / self.new)
        plan = self.scan()
        self.assertEqual(plan["moves"], [(self.old, self.new, "desktop")])
        self.assertFalse(plan["ops"] or plan["deleted"] or plan["removals"])
        with patch.object(sync, "copy", side_effect=AssertionError("retransmitted")):
            self.apply(plan)
        self.assertEqual((self.l / self.new).stat().st_ino, inode)
        self.assertNotIn(self.old, c.base_get())
        self.assertIn(self.new, c.base_get())
        self.assertEqual(self.scan()["ops"], [])
        (self.l / self.new).write_bytes(b"updated")
        self.assertEqual(self.scan()["ops"], [(self.new, "laptop")])

    def test_move_from_laptop_and_rename(self):
        new = "docs/汇报/新文件.docx"
        (self.l / "docs/汇报").mkdir()
        (self.l / self.old).rename(self.l / new)
        p = self.scan()
        self.assertEqual(p["moves"], [(self.old, new, "laptop")])
        self.assertFalse(handoff._ordinary(self.session, p, {}))
        self.assertEqual((self.d / new).read_bytes(), b"v1")
        self.assertFalse((self.d / self.old).exists())

    def test_case_only(self):
        new = "docs/报告.DOCX"
        (self.l / self.old).rename(self.l / new)
        plan = self.scan()
        self.assertEqual(len(plan["moves"]), 1)
        self.apply(plan)
        self.assertIn("报告.DOCX", [p.name for p in (self.d / "docs").iterdir()])
        self.assertFalse(self.scan()["moves"])

    def test_deletion_and_unrelated_new_file(self):
        (self.l / self.old).unlink()
        (self.l / self.new).write_bytes(b"new")
        p = self.scan()
        self.assertEqual(p["removals"], [self.old])
        self.assertEqual(p["ops"], [(self.new, "laptop")])
        self.apply(p)
        self.assertEqual((self.d / self.new).read_bytes(), b"new")
        self.assertFalse((self.d / self.old).exists())
        self.assertNotIn(self.old, c.base_get())
        self.assertFalse((c.STATE / "backups").exists())
        (self.d / self.old).write_bytes(b"v1")
        self.assertIn((self.old, "desktop"), self.scan()["ops"])

    def test_delete_edit_conflict(self):
        (self.d / self.old).unlink()
        (self.l / self.old).write_bytes(b"changed")
        p = self.scan()
        self.assertIn(self.old, p["conf"])
        self.assertFalse(p["removals"])
        self.apply(p)
        self.assertEqual((self.l / self.old).read_bytes(), b"changed")

    def test_reappearance_and_late_edits_block_delete(self):
        (self.d / self.old).unlink()
        plan = self.scan()
        (self.d / self.old).write_bytes(b"restored")
        self.assertTrue(self.session.apply(plan, False)[1])
        (self.d / self.old).unlink()
        (self.l / self.old).write_bytes(b"edited")
        self.assertTrue(self.session.apply(plan, False)[1])
        self.assertIn(self.old, c.base_get())
        self.assertEqual((self.l / self.old).read_bytes(), b"edited")

    def test_move_does_not_overwrite_late_destination(self):
        (self.d / self.old).rename(self.d / self.new)
        plan = self.scan()
        (self.l / self.new).write_bytes(b"third")
        self.assertTrue(self.session.apply(plan, False)[1])
        self.assertEqual((self.l / self.new).read_bytes(), b"third")
        self.assertEqual((self.l / self.old).read_bytes(), b"v1")
        self.assertIn(self.old, c.base_get())

    def test_rename_target_in_conflict_is_not_a_deletion(self):
        (self.d / self.old).rename(self.d / self.new)
        (self.l / self.new).write_bytes(b"occupied")
        p = self.scan()
        self.assertFalse(p["moves"] or p["removals"])
        self.assertIn(self.new, p["conf"])
        self.apply(p)
        self.assertTrue((self.l / self.old).exists())

    def test_move_source_changed(self):
        (self.d / self.old).rename(self.d / self.new)
        plan = self.scan()
        (self.d / self.new).write_bytes(b"late")
        self.assertTrue(self.session.apply(plan, False)[1])
        self.assertTrue((self.l / self.old).exists())

    def test_ambiguous_duplicates_keep_original(self):
        (self.d / self.old).rename(self.d / self.new)
        (self.d / "docs/副本.docx").write_bytes(b"v1")
        p = self.scan()
        self.assertFalse(p["removals"] or p["moves"] or p["ops"])
        self.apply(p)
        self.assertTrue((self.l / self.old).exists())

    def test_opposite_renames_need_review(self):
        (self.d / self.old).rename(self.d / self.new)
        (self.l / self.old).rename(self.l / "docs/b.docx")
        p = self.scan()
        self.assertFalse(p["removals"] or p["moves"] or p["ops"])
        self.assertEqual(len(p["conf"]), 2)

    def test_no_delete_after_copy_failure(self):
        (self.d / self.old).unlink()
        (self.d / self.new).write_bytes(b"new")
        p = self.scan()
        with patch.object(sync, "copy", side_effect=OSError("busy")):
            self.assertTrue(self.session.apply(p, False)[1])
        self.assertTrue((self.l / self.old).exists())

    def test_handoff_skip_or_remove(self):
        (self.d / self.old).unlink()
        p = self.scan()
        self.assertFalse(handoff._ordinary(self.session, p, {}))
        self.assertTrue((self.l / self.old).exists())
        self.assertFalse(handoff._ordinary(self.session, p, {self.old: "remove"}))
        self.assertFalse((self.l / self.old).exists())

    def test_move_selection_is_one_item(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from main import Window

        app = QApplication.instance() or QApplication([])
        (self.d / self.old).rename(self.d / self.new)
        with patch("main.read_prefs", return_value={}), patch("main.write_prefs"):
            win = Window()
            self.addCleanup(win.close)
            win.display(self.scan())
            self.assertEqual(win.files.rowCount(), 1)
            self.assertIn(self.old, win.files.item(0, 1).text())
            self.assertIn(self.new, win.files.item(0, 1).text())
            self.assertEqual(win.files.item(0, 3).text().strip(), "改名")
            win.search.setText("报告")
            self.assertFalse(win.files.isRowHidden(0))
            win.files.item(0, 0).setCheckState(Qt.Unchecked)
            self.assertFalse(win.selected_plan()["moves"])
            self.assertFalse(win.go.isEnabled())
            app.processEvents()

    def test_gui_marks_delete_and_can_opt_out(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QPushButton

        from handoff_ui import DesktopReview
        from main import Window
        from sync_confirmation import DeleteReview

        app = QApplication.instance() or QApplication([])
        (self.d / self.old).unlink()
        p = self.scan()
        with patch("main.read_prefs", return_value={}), patch("main.write_prefs"):
            win = Window()
            self.addCleanup(win.close)
            win.display(p)
            self.assertTrue(win.go.isEnabled())
            self.assertEqual(win.selected_plan()["removals"], [self.old])
            with (
                patch("main.confirm_sync", return_value=False) as question,
                patch.object(win, "run_action") as run,
            ):
                win.apply()
                self.assertEqual(question.call_args.args[-1], ["笔记本 · " + self.old])
                run.assert_not_called()
            win.conf.item(0, 0).setCheckState(Qt.Unchecked)
            self.assertEqual(win.selected_plan()["removals"], [])
            self.assertFalse(win.go.isEnabled())
            review = DesktopReview(win)
            review.show_plan(p)
            self.assertEqual(review.actions(), {self.old: "remove"})
            dlg = DeleteReview(win, "确认", "继续？", "测试", [], ["笔记本 · " + self.old])
            self.assertIn(self.old, dlg.paths.toPlainText())
            self.assertIn("#aa1924", dlg.paths.styleSheet())
            self.assertEqual(
                [b.text() for b in dlg.findChildren(QPushButton) if b.isDefault()], ["取消"]
            )
            app.processEvents()
