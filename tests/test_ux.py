"""Preview, selection and interrupted copies using temporary data only."""

import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_refresh import snapshot
from test_sync import Sandbox

import core as c
import file_changes as fc
import sync
from file_view import GROUP_LIMIT, path_lines
from main import Window


def plan(names):
    return dict(snapshot(names), base={}, moves=[], removals=[])


class Preview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(patch("main.write_prefs"))
        self.enterContext(patch("main.read_prefs", return_value={}))
        self.enterContext(patch("main.c.history", return_value=""))
        self.w = Window()
        self.addCleanup(self.w.close)
        self.w.mode.setCurrentIndex(2)
        self.w.selection = ["X"]

    def test_rename_shows_the_folder_once(self):
        self.assertEqual(path_lines("X/new.mp4", "X/old.mp4"), ("old.mp4  →  new.mp4", "X"))
        self.assertEqual(path_lines("Y/file.pdf", "X/file.pdf"), ("file.pdf", "X  →  Y"))

    def test_sort_preserves_checks_and_total(self):
        p = plan(["X/b.pdf", "X/a.txt", "X/c.zip"])
        p["files"]["desktop"]["X/b.pdf"] = ["a" * 64, 2010, 0]
        p["files"]["desktop"]["X/c.zip"] = ["c" * 64, 16, 0]
        self.w.display(p)
        table = self.w.files
        self.assertFalse(table.grouped)
        table.select_rows([0], False)
        table.sort_by(2)
        self.assertEqual([desktop[2] for _, desktop in table.entries()], [16, 120, 2010])
        self.assertEqual(self.w.metrics[0].text(), "2")
        self.assertEqual(self.w.metrics[1].text(), sync.size(136))
        self.assertFalse(table.checks()["X/b.pdf"])
        table.select_only(0)
        self.assertEqual(self.w.selected_plan()["ops"], [("X/c.zip", "desktop")])

    def test_group_checkbox_filters_and_refresh(self):
        names = [f"X/one/file-{i:02d}.txt" for i in range(GROUP_LIMIT + 25)] + ["X/two/book.pdf"]
        p = plan(names)
        w = self.w
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        w.display(p)
        self.app.processEvents()
        t = w.files
        self.assertTrue(t.grouped)
        header = t.groups["X/one"][0]
        w.search.setText("file-01")
        t.item(header, 0).setCheckState(Qt.Unchecked)
        w.search.clear()
        self.assertEqual(t.item(header, 0).checkState(), Qt.PartiallyChecked)
        self.assertEqual(len(w.checked()), len(names) - 1)
        t.toggle_all()
        w.tick_visible(False)
        self.assertEqual(len(w.checked()), len(names) - 1)
        t.toggle_all()
        t.verticalScrollBar().setValue(9)
        position = t.verticalScrollBar().value()
        self.assertGreater(position, 0)
        w.capture_checks()
        w.reset()
        w.display(plan(names + ["X/one/new.txt"]))
        self.app.processEvents()
        self.assertEqual(t.verticalScrollBar().value(), position)
        self.assertFalse(t.checks()[names[1]])
        self.assertTrue(t.checks()["X/one/new.txt"])


class Retry(unittest.TestCase):
    def test_retry_excludes_changed_files_and_new_work(self):
        before = plan(["a", "b", "c", "desktop"])
        after = plan(["a", "b", "c", "new"])
        after["files"]["desktop"]["b"] = ["b" * 64, 300, 100]
        after["ops"][2] = ("c", "laptop")
        after["removals"] = ["gone"]
        after["git"] = {"other": {"desktop": {"changes": {"README": "new"}}}}
        result = fc.retry_plan(before, after)
        self.assertEqual(result["ops"], [("a", "desktop")])
        self.assertFalse(result["removals"] or result["git"])

    def test_cancel_and_resume_keeps_the_old_file_until_verified(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        desktop, laptop = root / "desktop", root / "laptop"
        key = "docs/video.mp4"
        for home in (desktop, laptop):
            (home / "docs").mkdir(parents=True)
            (home / key).write_bytes(b"old")
        self.enterContext(patch.object(c, "ROOT", desktop))
        self.enterContext(patch.object(c, "STATE", desktop / "state"))
        self.enterContext(patch.object(c, "RESUME_BYTES", 1))
        self.enterContext(patch.object(sync, "ThreadPoolExecutor", lambda _: ThreadPoolExecutor(1)))
        session = sync.Session(lambda _: None)
        session.nodes = {"desktop": Sandbox(desktop), "laptop": Sandbox(laptop)}

        def scan():
            return session.scan("files", ["docs"])

        session.apply(scan(), False)
        data = b"video" * (2**20)
        (desktop / key).write_bytes(data)
        before = scan()
        session.cancel_event = threading.Event()
        session.progress = lambda *_: session.cancel_event.set()
        with self.assertRaises(fc.StopRequested):
            session.apply(before, False)
        self.assertEqual((laptop / key).read_bytes(), b"old")
        self.assertTrue(list((laptop / "state/partial").glob("*.part")))
        session.cancel_event.clear()
        session.progress = None
        original_seek = session.nodes["desktop"].seek
        offsets = []
        self.enterContext(
            patch.object(
                session.nodes["desktop"],
                "seek",
                side_effect=lambda n: offsets.append(n) or original_seek(n),
            )
        )
        (desktop / "docs/new.txt").write_bytes(b"new")
        _, errors = session.apply(fc.retry_plan(before, scan()), False)
        self.assertFalse(errors)
        self.assertTrue(offsets and offsets[0] > 0)
        self.assertEqual((laptop / key).read_bytes(), data)
        self.assertFalse((laptop / "docs/new.txt").exists())
        self.assertFalse(list((laptop / "state/partial").glob("*.part")))
