"""Manual transfers run only on sandboxed folders and synthetic Codex databases."""

import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_codex import fixture, seed, sql
from test_sync import Sandbox

import core as c
import cx_chats as ch
import manual_sync as m
import sync
from manual_dialog import ManualDialog

D, L = m.D, m.L


def execute(s, p, choices):
    return m.execute(s, p, choices, False, threading.Event(), lambda _: None)


class Files(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.d, self.l = root / D, root / L
        for home in (self.d, self.l):
            (home / "docs").mkdir(parents=True)
        self.enterContext(patch.object(c, "ROOT", self.d))
        self.enterContext(patch.object(c, "STATE", self.d / "state"))
        self.enterContext(patch.object(sync, "ThreadPoolExecutor", lambda _: ThreadPoolExecutor(1)))
        self.s = sync.Session(lambda _: None)
        self.s.nodes = {D: Sandbox(self.d), L: Sandbox(self.l)}
        self.a = "docs/论文.txt"
        self.b = "docs/slides.pdf"
        self.c = "docs/recording.mp3"
        (self.d / self.a).write_bytes(b"old")
        (self.l / self.b).write_bytes(b"old")
        (self.l / self.a).write_bytes(b"new-1")
        (self.d / self.b).write_bytes(b"new-2")
        (self.l / self.c).write_bytes(b"music")

    def scan(self):
        return m.scan(self.s, "files", ["docs"])

    def test_mixed_older_directions(self):
        with patch.object(self.s, "git_sync", side_effect=AssertionError("Git")):
            p = execute(self.s, self.scan(), {self.a: D, self.b: L})
        self.assertEqual((self.l / self.a).read_bytes(), b"old")
        self.assertEqual((self.d / self.b).read_bytes(), b"old")
        self.assertEqual(set(p["rows"]), {self.c})
        self.assertFalse((self.d / self.c).exists())
        self.assertEqual((self.l / self.c).read_bytes(), b"music")

    def test_only_selected_side_removed(self):
        execute(self.s, self.scan(), {self.c: "drop_laptop", self.a: "drop_desktop"})
        self.assertFalse((self.l / self.c).exists())
        self.assertFalse((self.d / self.a).exists())
        self.assertTrue((self.l / self.a).exists())
        self.assertNotIn(self.a, self.scan()["plan"]["removals"])

    def test_stale_delete_stops_all(self):
        p = self.scan()
        (self.d / self.c).write_bytes(b"appeared")
        with self.assertRaises(ValueError):
            execute(self.s, p, {self.c: "drop_laptop", self.a: D})
        self.assertEqual((self.l / self.a).read_bytes(), b"new-1")
        self.assertTrue((self.l / self.c).exists())

    def test_failed_copy_prevents_deletion(self):
        with (
            patch.object(sync, "copy", side_effect=OSError("blocked")),
            self.assertRaises(ValueError),
        ):
            execute(self.s, self.scan(), {self.a: D, self.c: "drop_laptop"})
        self.assertTrue((self.l / self.c).exists())

    def test_undeclared_or_missing_source_rejected(self):
        for choice in ({self.c: D}, {self.c: "drop_desktop"}, {"other": D}, {}):
            with self.assertRaises(ValueError):
                execute(self.s, self.scan(), choice)

    def test_manual_widget(self):
        app = QApplication.instance() or QApplication([])
        with patch.object(ManualDialog, "preview", lambda *_: None):
            dlg = ManualDialog(None, ["docs"])
            self.addCleanup(dlg.close)
            dlg.setAttribute(Qt.WA_DontShowOnScreen)
            dlg.show()
            app.processEvents()
            dlg.show_plan(self.scan())
            self.assertFalse(dlg.choices())
            dlg.batch(D)
            self.assertEqual(dlg.choices(), {self.a: D, self.b: D})
            pick = dlg.ensure_picker(self.b)
            pick.setCurrentIndex(pick.findData(L))
            self.assertEqual(dlg.choices()[self.b], L)
            dlg.items[self.c][0].setCheckState(0, Qt.Checked)
            self.assertEqual(dlg.choices()[self.c], "drop_laptop")
            dlg.search.setText("slides")
            self.assertIn("隐藏", dlg.info.text())
            with patch("manual_dialog.confirm_sync", return_value=False) as review:
                dlg.apply()
                self.assertIn(self.c, review.call_args.args[5][0])
            dlg.batch("")
            self.assertFalse(dlg.choices())
            dlg.show_plan(self.scan())
            self.assertFalse(dlg.choices())


class Chats(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.d, self.l = root / D, root / L
        self.s = SimpleNamespace(
            nodes={D: fixture(self.d), L: fixture(self.l)}, note=lambda _: None, errors=[]
        )
        self.enterContext(patch.object(ch, "running", return_value=False))
        self.enterContext(patch.object(c, "history"))

    def scan(self):
        return m.scan(self.s, "chats", [])

    def test_batch_probe_skips_only_bad_row_and_never_reuses_preview(self):
        good, bad = seed(self.d), seed(self.d)
        node = self.s.nodes[D]
        batch = node.cx_probe_batch

        def fault(expected, limits):
            results = batch(expected, limits)
            results[bad] = "读取失败"
            return results

        with patch.object(node, "cx_probe_batch", side_effect=fault) as many:
            preview = self.scan()
            self.assertEqual(set(preview["rows"]), {good})
            self.assertIn("读取失败", preview["skip_details"][0]["reason"])
            many.assert_called_once()
            ids = {good, bad}
            with patch.object(node, "cx_probe", wraps=node.cx_probe) as single:
                self.assertEqual(set(m.scan(self.s, "chats", [], only=ids)["rows"]), ids)
                self.assertEqual(set(m.scan(self.s, "chats", [], verify=ids)["rows"]), ids)
                self.assertEqual(single.call_count, 4)
            many.assert_called_once()

    def test_force_older_and_project(self):
        uid = seed(self.d, project=True, lines=("old",), age=18 * 86400)
        seed(self.l, uid, lines=("old", "new"), age=300)
        p = self.scan()
        job = p["rows"][uid]["copies"][D]
        with self.assertRaises(ValueError):
            ch.validate_fork(dict(job, manual_from=None))
        self.assertFalse(execute(self.s, p, {uid: D})["rows"])
        self.assertEqual(sql(self.l, ch.HISTORY, "SELECT item FROM thread_items"), [("old",)])
        self.assertEqual(
            sql(self.l, ch.STATE, "SELECT project_id FROM threads"), [("laptopserver",)]
        )

    def test_tied_manual_opposite_directions(self):
        a = seed(self.d, lines=("A",))
        seed(self.l, a, lines=("B",))
        b = seed(self.d, lines=("C",))
        seed(self.l, b, lines=("D",))
        execute(self.s, self.scan(), {a: D, b: L})
        for home in (self.d, self.l):
            self.assertEqual(
                sorted(sql(home, ch.HISTORY, "SELECT item FROM thread_items")), [("A",), ("D",)]
            )

    def test_recent_only_and_delete(self):
        keep = seed(self.d)
        uid = seed(self.l, project=True, compressed=True)
        old = seed(self.l, age=18 * 86400)
        archived = seed(self.l)
        sql(self.l, ch.STATE, "UPDATE threads SET archived=1 WHERE id=?", archived)
        snap = self.scan()
        self.assertEqual(set(snap["rows"]), {uid, keep})
        with patch.object(ch, "running", return_value=True), self.assertRaises(ValueError):
            execute(self.s, snap, {uid: "drop_laptop"})
        execute(self.s, snap, {uid: "drop_laptop"})
        self.assertEqual(
            {x[0] for x in sql(self.l, ch.STATE, "SELECT id FROM threads")}, {old, archived}
        )
        self.assertFalse(
            sql(self.l, ch.HISTORY, "SELECT item FROM thread_items WHERE thread_id=?", uid)
        )
        self.assertFalse(list((self.l / "sessions").glob("*" + uid + "*")))
        self.assertTrue(sql(self.d, ch.STATE, "SELECT id FROM threads WHERE id=?", keep))

    def test_linked_child_and_late_edit(self):
        uid = seed(self.l)
        p = self.scan()
        other = seed(self.l)
        sql(
            self.l,
            ch.STATE,
            "UPDATE threads SET attached_thread_parent_id=? WHERE id=?",
            uid,
            other,
        )
        with self.assertRaises(ValueError):
            execute(self.s, p, {uid: "drop_laptop"})
        self.assertTrue(sql(self.l, ch.STATE, "SELECT id FROM threads WHERE id=?", uid))
        seed(self.d, uid, lines=("new",))
        with self.assertRaises(ValueError):
            execute(self.s, p, {uid: "drop_laptop"})

    def test_failed_sql_delete_retains_history(self):
        uid = seed(self.l)
        sql(
            self.l,
            ch.STATE,
            "CREATE TRIGGER block BEFORE DELETE ON threads BEGIN SELECT RAISE(ABORT,'protected'); END",
        )
        with self.assertRaisesRegex(Exception, "protected"):
            execute(self.s, self.scan(), {uid: "drop_laptop"})
        self.assertTrue(
            sql(self.l, ch.HISTORY, "SELECT item FROM thread_items WHERE thread_id=?", uid)
        )
        self.assertTrue(list((self.l / "sessions").glob("*" + uid + "*")))

    def test_unchanged_chat_with_project_move(self):
        uid = seed(self.d, project=True)
        seed(self.l, uid, project=False)
        p = self.scan()
        self.assertTrue(p["rows"][uid]["project_only"])
        self.assertFalse(execute(self.s, p, {uid: L})["rows"])
        self.assertIsNone(
            sql(self.d, ch.STATE, "SELECT project_id FROM threads WHERE id=?", uid)[0][0]
        )

    def test_missing_chat_copy_and_stale_hash(self):
        uid = seed(self.l)
        snap = self.scan()
        self.assertFalse(execute(self.s, snap, {uid: L})["rows"])
        other = seed(self.d)
        snap = self.scan()
        path = next((self.d / "sessions").glob("*" + other + "*"))
        stamp = path.stat()
        path.write_bytes(path.read_bytes().replace(b"hello", b"world"))
        import os

        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "变化"):
            execute(self.s, snap, {other: "drop_desktop"})
        self.assertTrue(path.exists())

    def test_delete_one_chat_keeps_other(self):
        uid = seed(self.d, lines=("notebook", "desktop"))
        seed(self.l, uid, lines=("notebook",))
        p = execute(self.s, self.scan(), {uid: "drop_desktop"})
        self.assertEqual(list(p["rows"][uid]["meta"]), [L])
        self.assertTrue(sql(self.l, ch.STATE, "SELECT id FROM threads WHERE id=?", uid))
