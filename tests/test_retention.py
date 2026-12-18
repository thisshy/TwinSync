"""Exercise the real file and Codex choices against isolated desktop/laptop fixtures."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import test_manual as previous
from test_codex import seed, sql
from test_manual import D, L, execute

import cx_chats as ch
import cx_plan
import manual_sync as m
import retention as r


class RetainedFiles(unittest.TestCase):
    setUp = previous.Files.setUp
    scan = previous.Files.scan

    def folders(self):
        return m.scan(self.s, "folders", ["docs"])

    def rules(self):
        return m.scan(self.s, "rules", [])

    def auto(self):
        return self.s.scan("files", ["docs"])

    def test_delete_existing_suppresses_auto_and_resolves(self):
        old = self.auto()
        execute(self.s, self.scan(), {self.a: "keep_desktop"})
        self.assertTrue((self.d / self.a).exists())
        self.assertFalse((self.l / self.a).exists())
        with self.assertRaisesRegex(ValueError, "保留"):
            self.s.apply(old, False)
        (self.d / self.a).write_bytes(b"newer")
        for side in D, L:
            with patch.object(m.c, "SIDE", side):
                p = self.auto()
                self.assertNotIn(self.a, p["files"][D])
                self.assertNotIn(self.a, p["deleted"])
                self.assertFalse(any(k == self.a for k, _ in p["ops"]))
        q = self.rules()
        self.assertEqual(len(q["rows"]), 1)
        execute(self.s, q, {next(iter(q["rows"])): m.RESTORE})
        self.assertIn((self.a, D), self.auto()["ops"])
        self.assertFalse((self.l / self.a).exists())

    def test_single_copy_then_rename_and_edit(self):
        execute(self.s, self.scan(), {self.c: "keep_laptop"})
        new = "docs/renamed.mp3"
        (self.l / self.c).rename(self.l / new)
        (self.l / new).write_bytes(b"edited")
        self.assertNotIn(new, self.auto()["files"][L])
        self.assertIn(r.token("files", new), self.rules()["rows"])

    def test_equal_files_and_both_delete(self):
        (self.d / self.c).write_bytes(b"music")
        self.assertNotIn(self.c, self.scan()["rows"])
        p = m.scan(self.s, "files", ["docs"], include_equal=True)
        execute(self.s, p, {self.c: m.BOTH, self.b: "keep_laptop"})
        for root in (self.d, self.l):
            self.assertFalse((root / self.c).exists())
        self.assertTrue((self.l / self.b).exists())
        self.assertFalse((self.d / self.b).exists())
        self.assertNotIn(self.b, self.auto()["files"][L])

    def test_folder_tree_new_content_move_restore(self):
        key = "docs/sub"
        for root in (self.d, self.l):
            (root / key / "more").mkdir(parents=True)
            (root / key / "more/doc.txt").write_text("document", encoding="utf8")
        (self.l / key / "extra.txt").write_text("extra")
        p = self.folders()
        lines, deletes = m.details(p, {key: "keep_desktop"})
        self.assertTrue(any("extra.txt" in name for name in deletes))
        execute(self.s, p, {key: "keep_desktop"})
        self.assertFalse((self.l / key).exists())
        self.assertTrue((self.d / key).exists())
        (self.d / key / "more/new.txt").write_text("new")
        (self.d / key / "empty").mkdir()
        (self.d / "docs/submarine.txt").write_text("sibling")
        auto = self.auto()
        self.assertFalse(any(k.startswith(key + "/") for k in auto["files"][D]))
        self.assertIn(("docs/submarine.txt", D), auto["ops"])
        self.assertFalse(any(k.startswith(key) for k, _ in auto["dirs"]))
        (self.d / key).rename(self.d / "docs/renamed")
        self.assertNotIn("docs/renamed/more/new.txt", self.auto()["files"][D])
        rules = self.rules()
        self.assertIn("path:docs/renamed", rules["rows"])
        execute(self.s, rules, {"path:docs/renamed": m.RESTORE})
        self.assertIn(("docs/renamed/more/new.txt", D), self.auto()["ops"])

    def test_both_folders_and_empty_subdirs(self):
        for home in (self.d, self.l):
            (home / "docs/mixed/deep/empty").mkdir(parents=True)
            (home / "docs/mixed/deep" / (home.name + ".txt")).write_text(home.name)
        execute(self.s, self.folders(), {"docs/mixed": m.BOTH})
        for home in (self.d, self.l):
            self.assertFalse((home / "docs/mixed").exists())
            self.assertTrue((home / self.a).exists())
        self.assertFalse(self.rules()["rows"])

    def test_ignored_and_late_children_are_never_deleted(self):
        p = self.folders()
        (self.l / "docs/new").write_text("new")
        with self.assertRaises(ValueError):
            execute(self.s, p, {"docs": m.BOTH})
        (self.l / "docs/node_modules").mkdir()
        (self.l / "docs/node_modules/test").write_text("ignored")
        with self.assertRaises(ValueError):
            execute(self.s, self.folders(), {"docs": m.BOTH})
        self.assertTrue((self.d / self.a).exists())
        self.assertTrue((self.l / "docs/node_modules/test").exists())

    def test_no_overlapping_selection(self):
        (self.d / "docs/child").mkdir()
        with self.assertRaisesRegex(ValueError, "父文件夹"):
            execute(self.s, self.folders(), {"docs": m.BOTH, "docs/child": "keep_desktop"})

    def test_interrupted_two_side_delete_wont_repopulate(self):
        with patch.object(self.s.nodes[L], "remove_synced", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                execute(self.s, self.scan(), {self.a: m.BOTH})
        self.assertTrue((self.l / self.a).exists())
        self.assertNotIn((self.a, L), self.auto()["ops"])
        self.assertEqual(len(self.rules()["rows"]), 1)


class RetainedChats(unittest.TestCase):
    setUp = previous.Chats.setUp
    scan = previous.Chats.scan

    def test_retained_after_rename_new_turn_and_release(self):
        uid = seed(self.l, lines=("one",))
        seed(self.d, uid, lines=("two",))
        execute(self.s, self.scan(), {uid: "keep_laptop"})
        sql(self.l, ch.STATE, "UPDATE threads SET title='changed' WHERE id=?", uid)
        sql(self.l, ch.HISTORY, "INSERT INTO thread_turns VALUES(?,?,1,'completed')", uid, "new")
        sql(self.l, ch.HISTORY, "INSERT INTO thread_items VALUES(?,?)", uid, "new")
        self.assertFalse(cx_plan.scan(self.s, ["chats"])["rows"])
        q = m.scan(self.s, "rules", [])
        execute(self.s, q, {"chat:" + uid: m.RESTORE})
        self.assertEqual(len(cx_plan.scan(self.s, ["chats"])["rows"]), 1)
        self.assertFalse(sql(self.d, ch.STATE, "SELECT id FROM threads"))

    def test_mirror_delete_requires_both_idle(self):
        uid = seed(self.l)
        seed(self.d, uid)
        p = m.scan(self.s, "chats", [], include_equal=True)
        with patch.object(self.s.nodes[D], "cx_busy", return_value=True):
            with self.assertRaises(ValueError):
                execute(self.s, p, {uid: m.BOTH})
        for home in (self.d, self.l):
            self.assertTrue(sql(home, ch.STATE, "SELECT id FROM threads"))
        execute(self.s, p, {uid: m.BOTH})
        for home in (self.d, self.l):
            self.assertFalse(sql(home, ch.STATE, "SELECT id FROM threads"))

    def test_single_chat_stale_auto_plan(self):
        uid = seed(self.d)
        old = cx_plan.scan(self.s, ["chats"])
        jobs = [j for row in old["rows"] for js in row["choices"].values() for j in js]
        execute(self.s, self.scan(), {uid: "keep_desktop"})
        with self.assertRaisesRegex(ValueError, "保留"):
            cx_plan.apply(self.s, old, jobs)
        self.assertFalse(cx_plan.scan(self.s, ["chats"])["rows"])

    def test_two_side_delete_blocked_by_dependent_thread(self):
        uid = seed(self.d)
        seed(self.l, uid, lines=("different",))
        child = seed(self.l)
        sql(
            self.l,
            ch.STATE,
            "UPDATE threads SET attached_thread_parent_id=? WHERE id=?",
            uid,
            child,
        )
        with self.assertRaises(ValueError):
            execute(self.s, self.scan(), {uid: m.BOTH})
        self.assertTrue(sql(self.d, ch.STATE, "SELECT id FROM threads WHERE id=?", uid))


class RetentionUI(unittest.TestCase):
    def test_visible_selection_and_release(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from manual_dialog import ManualDialog

        app = QApplication.instance() or QApplication([])
        with patch.object(ManualDialog, "run", lambda *args, **kwargs: None):
            dlg = ManualDialog(None, [])
            self.addCleanup(dlg.close)
            dlg.setAttribute(Qt.WA_DontShowOnScreen)
            dlg.show()
            app.processEvents()
            rows = {
                f"k{i}": dict(
                    copies={},
                    title=f"item{i}",
                    meta={s: ["a" * 64, 1, 1700000000000000000] for s in (D, L)},
                    same=True,
                )
                for i in range(180)
            }
            dlg.show_plan(dict(kind="files", rows=rows, skipped=0))
            dlg.batch(D)
            self.assertFalse(dlg.choices())
            combo = dlg.ensure_picker("k10")
            combo.setCurrentIndex(combo.findData("keep_laptop"))
            combo = dlg.ensure_picker("k0")
            combo.setCurrentIndex(combo.findData("drop_both"))
            self.assertEqual(dlg.choices(), {"k10": "keep_laptop", "k0": "drop_both"})
            with patch("manual_dialog.confirm_sync", return_value=False) as review:
                dlg.apply()
            self.assertEqual(len(review.call_args.args[5]), 3)
            dlg.kind.setCurrentIndex(dlg.kind.findData("rules"))
            dlg.show_plan(
                dict(
                    kind="rules",
                    rows={"path:a": dict(title="a", meta={D: {}}, copies={})},
                    skipped=0,
                )
            )
            item = dlg.items["path:a"][0]
            item.setCheckState(0, Qt.Checked)
            self.assertEqual(dlg.choices(), {"path:a": m.RESTORE})
            dlg.batch("")
            self.assertFalse(dlg.choices())
